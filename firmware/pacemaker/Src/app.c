/*
 * app.c - the pacemaker's tasks and the two ways of scheduling them.
 * Written for this project.
 *
 * RTOS mode (normal): separate FreeRTOS tasks, the pace task has the top
 * priority and preempts everything else the moment a pacing event is due.
 *
 * Super-loop mode (for comparison): the same functions are called one after
 * another from a single loop, like bare-metal firmware without an RTOS.
 * Nothing can interrupt a long job, so pacing waits until it finishes.
 * The pacing code (pacer_service) is identical in both modes.
 */
#include "app.h"
#include "main.h"
#include "FreeRTOS.h"
#include "task.h"
#include "link.h"
#include "pacer.h"
#include "safety.h"
#include "trace.h"
#include <string.h>
#include <stdlib.h>

#define FW_VERSION "0.8.0"

#define PRIO_PACE       (configMAX_PRIORITIES - 1)
#define PRIO_MONITOR    (configMAX_PRIORITIES - 2)
#define PRIO_TELEMETRY  (tskIDLE_PRIORITY + 3)
#define PRIO_PROGRAMMER (tskIDLE_PRIORITY + 2)
#define PRIO_DIAG       (tskIDLE_PRIORITY + 1)

#define DIAG_PERIOD_MS   97u        /* not a divisor of the pacing interval */
#define UPLOAD_MS        3000u

typedef enum { SCHED_RTOS = 0, SCHED_LOOP } sched_t;

static TaskHandle_t h_pace, h_telem, h_prog, h_diag, h_upload, h_loop, h_mon;

/* Task check-ins for the monitor (time of the last sign of life, us). */
enum { WD_PACE, WD_TELEM, WD_PROG, WD_DIAG, WD_COUNT };
static const char *const wd_name[WD_COUNT] = { "pace", "telem", "prog", "diag" };
static volatile uint32_t wd_seen[WD_COUNT];
#define WD_LIMIT_US 1000000u              /* silent this long = stuck */
static volatile int hang_diag;            /* fault injection */
static uint32_t diag_restarts;
static inline void checkin(int id) { wd_seen[id] = us_now(); }
static volatile sched_t sched = SCHED_RTOS;
static volatile uint32_t load_pct = 0;           /* diagnostics CPU share */
static volatile int upload_req;
static uint32_t iters_per_ms;                    /* work calibration */
static volatile float work_sink;

/* ------------------------------------------------------------------ work */

/* A fixed amount of arithmetic, standing in for heart-rate-variability
 * analysis. Counted in iterations, not time, so both modes do equal work. */
/* Always optimised, so the loop runs in registers. At -O0 (Debug) its variables
   lived on the stack, and main()'s stack (top of RAM, used for calibration) is
   ~12 % slower than task stacks (FreeRTOS heap): calibration said 3 s of work,
   tasks finished it in 2.6 s. Measured on the board, 2026-12-16. */
__attribute__((noinline, optimize("O2"))) static void do_work(uint32_t iters)
{
  float a = 1.0f, b = 0.999f;
  for (uint32_t i = 0; i < iters; i++) { a = a * b + 0.0001f; b = b * 0.99999f + 0.00001f; }
  work_sink = a + b;
}

static void calibrate_work(void)
{
  /* Fastest of three ~100 ms runs with interrupts off = pure CPU time. */
  uint32_t best = 0xFFFFFFFFu;
  for (int pass = 0; pass < 3; pass++) {
    __disable_irq();
    volatile uint32_t n = 500000u;           /* not a constant: same code path as the real jobs */
    uint32_t t0 = us_now();
    do_work(n);
    uint32_t us = us_now() - t0;
    __enable_irq();
    if (us < best) best = us;
  }
  iters_per_ms = (uint32_t)(500000ull * 1000u / best);
}

static void work_ms(uint32_t ms) { do_work(ms * iters_per_ms); }

/* ------------------------------------------------- shared job functions */

static void telemetry_step(void)
{
  pacer_stats_t s;
  pacer_get_stats(&s);
  link_printf("T %lu paces=%lu senses=%lu vr=%lu apaces=%lu asenses=%lu perr=%lu/%lu slat=%lu/%lu sched=%s load=%lu drops=%lu\n",
              (unsigned long)us_now(), (unsigned long)s.paces, (unsigned long)s.senses,
              (unsigned long)s.refractory_senses, (unsigned long)s.apaces, (unsigned long)s.asenses,
              (unsigned long)s.pace_err_last_us, (unsigned long)s.pace_err_max_us,
              (unsigned long)s.sense_lat_last_us, (unsigned long)s.sense_lat_max_us,
              sched == SCHED_RTOS ? "rtos" : "loop", (unsigned long)load_pct,
              (unsigned long)link_tx_dropped());
}

static void diag_step(void)
{
  if (hang_diag) {                         /* simulated bug: endless loop */
    link_printf("I diag hung (injected fault)\n");
    for (;;) do_work(1000);
  }
  if (load_pct) work_ms(DIAG_PERIOD_MS * load_pct / 100u);
}

/* Download a stored ECG episode: long, but not urgent. */
static void upload_job(void)
{
  uint32_t t_up = us_now();
  link_printf("I upload start\n");
  for (uint32_t i = 0; i < 10; i++) work_ms(UPLOAD_MS / 10u);
  link_printf("I upload done %lu ms\n", (unsigned long)((us_now() - t_up) / 1000u));
}

#define mode_name pacer_mode_name

static void set_sched(sched_t s);

/* "#cmd [arg]" lines from the PC, like a doctor's programmer wand. */
static void handle_command(link_line_t *l)
{
  pacer_cfg_t c;
  char *cmd = strtok(l->text, " ");
  char *val = strtok(NULL, " ");
  if (!cmd) return;
  long v = val ? strtol(val, NULL, 10) : -1;
  pacer_get_cfg(&c);

  if (!strcmp(cmd, "ping")) {
    link_printf("R pong %lu\n", (unsigned long)us_now());
  } else if (!strcmp(cmd, "ver")) {
    link_printf("R ver %s\n", FW_VERSION);
  } else if (!strcmp(cmd, "mode") && val) {
    if      (!strcmp(val, "vvi")) c.mode = PACE_VVI;
    else if (!strcmp(val, "ddd")) c.mode = PACE_DDD;
    else if (!strcmp(val, "voo")) c.mode = PACE_VOO;
    else if (!strcmp(val, "off")) c.mode = PACE_OFF;
    else { link_printf("R err mode\n"); return; }
    pacer_set_cfg(&c);
    link_printf("R ok mode %s\n", mode_name(c.mode));
  } else if (!strcmp(cmd, "lrl") && v >= 30 && v <= 120) {
    c.lower_rate_bpm = (uint16_t)v; pacer_set_cfg(&c);
    link_printf("R ok lrl %ld\n", v);
  } else if (!strcmp(cmd, "vrp") && v >= 150 && v <= 500) {
    c.vrp_ms = (uint16_t)v; pacer_set_cfg(&c);
    link_printf("R ok vrp %ld\n", v);
  } else if (!strcmp(cmd, "avd") && v >= 80 && v <= 300) {
    c.av_delay_ms = (uint16_t)v; pacer_set_cfg(&c);
    link_printf("R ok avd %ld\n", v);
  } else if (!strcmp(cmd, "pvarp") && v >= 150 && v <= 500) {
    c.pvarp_ms = (uint16_t)v; pacer_set_cfg(&c);
    link_printf("R ok pvarp %ld\n", v);
  } else if (!strcmp(cmd, "url") && v >= 80 && v <= 180) {
    c.upper_rate_bpm = (uint16_t)v; pacer_set_cfg(&c);
    link_printf("R ok url %ld\n", v);
  } else if (!strcmp(cmd, "magnet") && (v == 0 || v == 1)) {
    pacer_set_magnet((int)v);
    link_printf("R ok magnet %ld\n", v);
  } else if (!strcmp(cmd, "load") && v >= 0 && v <= 90) {
    load_pct = (uint32_t)v;
    link_printf("R ok load %ld\n", v);
  } else if (!strcmp(cmd, "hang") && val && !strcmp(val, "diag")) {
    hang_diag = 1;
    link_printf("R ok hang diag\n");
  } else if (!strcmp(cmd, "upload")) {
    upload_req = 1;
    if (sched == SCHED_RTOS) xTaskNotifyGive(h_upload);
    link_printf("R ok upload\n");
  } else if (!strcmp(cmd, "sched") && val) {
    sched_t s = !strcmp(val, "loop") ? SCHED_LOOP : SCHED_RTOS;
    link_printf("R ok sched %s\n", s == SCHED_LOOP ? "loop" : "rtos");
    set_sched(s);
  } else if (!strcmp(cmd, "reset")) {
    pacer_reset_stats();
    link_printf("R ok reset\n");
  } else if (!strcmp(cmd, "cfg")) {
    link_printf("R cfg mode=%s lrl=%u vrp=%u avd=%u pvarp=%u url=%u magnet=%d sched=%s load=%lu work=%lu/ms\n",
                mode_name(c.mode), c.lower_rate_bpm, c.vrp_ms, c.av_delay_ms, c.pvarp_ms,
                c.upper_rate_bpm, pacer_magnet(),
                sched == SCHED_RTOS ? "rtos" : "loop", (unsigned long)load_pct,
                (unsigned long)iters_per_ms);
  } else {
    link_printf("R err unknown '%s'\n", cmd);
  }
}

/* ------------------------------------------------------------ RTOS mode */

static void wake_pace_task(void)
{
  if (!h_pace) return;
  if (__get_IPSR() != 0u) {
    BaseType_t woken = pdFALSE;
    vTaskNotifyGiveFromISR(h_pace, &woken);
    portYIELD_FROM_ISR(woken);
  } else {
    xTaskNotifyGive(h_pace);
  }
}

static void pace_task(void *arg)
{
  (void)arg;
  pacer_service();                     /* events raised before the scheduler ran */
  for (;;) {
    ulTaskNotifyTake(pdTRUE, pdMS_TO_TICKS(200));   /* timeout only for the check-in */
    pacer_service();
    checkin(WD_PACE);
  }
}

static void telemetry_task(void *arg)
{
  (void)arg;
  TickType_t last = xTaskGetTickCount();
  for (unsigned n = 1;; n++) {
    vTaskDelayUntil(&last, pdMS_TO_TICKS(100));
    trace_drain();                         /* context switches, every 100 ms */
    if (n % 5u == 0u) telemetry_step();    /* every 500 ms */
    if (n % 10u == 0u) cpu_report();       /* once a second */
    checkin(WD_TELEM);
  }
}

static void diag_task(void *arg)
{
  (void)arg;
  TickType_t last = xTaskGetTickCount();
  for (;;) { vTaskDelayUntil(&last, pdMS_TO_TICKS(DIAG_PERIOD_MS)); diag_step(); checkin(WD_DIAG); }
}

static void upload_task(void *arg)
{
  (void)arg;
  for (;;) {
    ulTaskNotifyTake(pdTRUE, portMAX_DELAY);
    if (upload_req) { upload_req = 0; upload_job(); }
  }
}

static void programmer_task(void *arg)
{
  (void)arg;
  link_line_t l;
  for (;;) {
    if (link_get_line(&l, 200)) handle_command(&l);
    checkin(WD_PROG);
  }
}

/* Monitor: kicks the hardware watchdog only while every critical task is
 * alive. A stuck diagnostics task is restarted instead, because pacing does
 * not depend on it. */
static void monitor_task(void *arg)
{
  (void)arg;
  for (;;) {
    vTaskDelay(pdMS_TO_TICKS(100));
    uint32_t now = us_now();
    int healthy = 1;
    for (int i = 0; i < WD_COUNT; i++) {
      uint32_t silent = now - wd_seen[i];
      if (silent < WD_LIMIT_US) continue;
      if (i == WD_DIAG) {
        vTaskDelete(h_diag);
        hang_diag = 0;
        diag_restarts++;
        xTaskCreate(diag_task, "diag", 256, NULL, PRIO_DIAG, &h_diag);
        checkin(WD_DIAG);
        link_printf("W restarted diag after %lu ms silent (restarts=%lu), pacing unaffected\n",
                    (unsigned long)(silent / 1000u), (unsigned long)diag_restarts);
      } else {
        static int reported;
        if (!reported) { reported = 1; link_printf("W %s stuck for %lu ms: watchdog reset coming\n", wd_name[i], (unsigned long)(silent / 1000u)); }
        healthy = 0;
      }
    }
    if (healthy) iwdg_kick();
  }
}

/* ------------------------------------------------------ super-loop mode */

/* Runs at the top priority and never blocks, so while it is resumed no other
 * task runs: exactly a bare-metal while(1) loop. */
static void superloop_task(void *arg)
{
  (void)arg;
  link_line_t l;
  for (;;) {
    vTaskSuspend(NULL);                       /* parked until selected */
    uint32_t t_tel = us_now(), t_diag = us_now();
    unsigned n_tel = 0;
    while (sched == SCHED_LOOP) {
      iwdg_kick();                          /* the loop itself is the only sign of life */
      /* Each step is marked in the trace only when it has work, so the monitor
         can show which step the loop is stuck in; polling itself is STEP_POLL. */
      if (pacer_pending) { trace_step(STEP_PACE); pacer_service(); trace_step(STEP_POLL); }
      uint32_t now = us_now();
      if (now - t_tel >= 100000u)  {
        t_tel += 100000u; n_tel++;
        trace_step(STEP_TELEM);
        if (n_tel % 5u == 0u) telemetry_step();
        if (n_tel % 10u == 0u) cpu_report();
        trace_step(STEP_POLL);
        trace_drain();
      }
      if (now - t_diag >= DIAG_PERIOD_MS * 1000u) {
        t_diag += DIAG_PERIOD_MS * 1000u;
        trace_step(STEP_DIAG); trace_drain();   /* tell the monitor before a long (or hung) step */
        diag_step(); trace_step(STEP_POLL);
      }
      if (upload_req) { upload_req = 0; trace_step(STEP_UPLOAD); trace_drain(); upload_job(); trace_step(STEP_POLL); }
      if (link_get_line(&l, 0)) { trace_step(STEP_CMD); handle_command(&l); trace_step(STEP_POLL); }
    }
  }
}

static void set_sched(sched_t s)
{
  if (s == sched) return;
  TaskHandle_t app[] = { h_mon, h_pace, h_telem, h_diag, h_upload, h_prog };
  if (s == SCHED_LOOP) {
    sched = SCHED_LOOP;
    for (unsigned i = 0; i < sizeof app / sizeof app[0]; i++)
      if (app[i] != xTaskGetCurrentTaskHandle()) vTaskSuspend(app[i]);
    /* Preempts the caller at once. The caller (programmer task) stays ready
       but never runs again until RTOS mode is back: the loop never blocks. */
    vTaskResume(h_loop);
  } else {
    sched = SCHED_RTOS;                       /* superloop leaves its while  */
    for (int i = 0; i < WD_COUNT; i++) checkin(i);   /* fresh start for the monitor */
    for (unsigned i = 0; i < sizeof app / sizeof app[0]; i++) vTaskResume(app[i]);
    xTaskNotifyGive(h_pace);                  /* catch up on pending events  */
    if (upload_req) xTaskNotifyGive(h_upload);
    /* returning lets superloop_task reach vTaskSuspend(NULL) */
  }
}

/* --------------------------------------------------------------- start */

void app_start(void)
{
  calibrate_work();
  pacer_set_notify(wake_pace_task);
  pacer_init();

  for (int i = 0; i < WD_COUNT; i++) checkin(i);
  xTaskCreate(pace_task,       "pace",   384, NULL, PRIO_PACE,       &h_pace);
  xTaskCreate(monitor_task,    "monitor",256, NULL, PRIO_MONITOR,    &h_mon);
  xTaskCreate(superloop_task,  "loop",   512, NULL, PRIO_PACE,       &h_loop);
  xTaskCreate(telemetry_task,  "telem",  512, NULL, PRIO_TELEMETRY,  &h_telem);
  xTaskCreate(programmer_task, "prog",   512, NULL, PRIO_PROGRAMMER, &h_prog);
  xTaskCreate(diag_task,       "diag",   256, NULL, PRIO_DIAG,       &h_diag);
  xTaskCreate(upload_task,     "upload", 384, NULL, PRIO_DIAG,       &h_upload);

  link_printf("I hello g474-pacemaker-rtos fw=%s clk=%lu work=%lu/ms reset=%s\n", FW_VERSION,
              (unsigned long)SystemCoreClock, (unsigned long)iters_per_ms, safety_reset_cause());
  iwdg_start();
}
