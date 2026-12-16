/*
 * Host unit tests for pacer.c (the real file, compiled against fakes/).
 * A fake 1 us clock is advanced event by event; the TIM2 compare "fires" when
 * the clock reaches its deadline, optionally serviced late to imitate a busy
 * super-loop. Every marker line the pacer prints is recorded and checked.
 *
 *   make -C firmware/tests        (runs in CI)
 */
#include <stdio.h>
#include <stdarg.h>
#include <string.h>
#include <stdint.h>
#include "main.h"
#include "link.h"
#include "pacer.h"

FakeTim fake_tim2;
int fake_led;
uint32_t fake_now;

void TIM2_IRQHandler(void);

/* ------------------------------------------------------------ recording */
#define MAXM 4096
static struct { char kind[3]; uint32_t t, extra; } mk[MAXM];
static int nmk;

void link_printf(const char *fmt, ...)
{
  char buf[200];
  va_list ap;
  va_start(ap, fmt);
  vsnprintf(buf, sizeof buf, fmt, ap);
  va_end(ap);
  char k[3];
  unsigned long t, x;
  if (sscanf(buf, "M %2s %lu %lu", k, &t, &x) == 3 && nmk < MAXM) {
    memcpy(mk[nmk].kind, k, 3);
    mk[nmk].t = (uint32_t)t;
    mk[nmk].extra = (uint32_t)x;
    nmk++;
  }
}

/* --------------------------------------------------------- tiny harness */
static int fails, checks;
#define CHECK(cond, ...) do { checks++; if (!(cond)) { fails++; \
  printf("  FAIL %s:%d: ", __func__, __LINE__); printf(__VA_ARGS__); printf("\n"); } } while (0)

static uint32_t service_delay_us;      /* > 0 imitates a late (busy) scheduler */
static uint32_t t0;                    /* test start time (lets us test wrap) */

#define MS(x) ((uint32_t)((x) * 1000.0 + 0.5))
static uint32_t T(double ms) { return t0 + MS(ms); }

static int timer_armed(void) { return (fake_tim2.DIER & TIM_DIER_CC1IE) != 0; }
static int32_t tdiff(uint32_t a, uint32_t b) { return (int32_t)(a - b); }

static void drain(void) { while (pacer_pending) pacer_service(); }

/* Advance the clock to t, firing the pacing timer whenever it comes due. */
static void run_to(uint32_t t)
{
  drain();
  while (timer_armed() && tdiff(fake_tim2.CCR1, t) <= 0) {
    fake_now = fake_tim2.CCR1;
    fake_tim2.SR |= TIM_SR_CC1IF;
    TIM2_IRQHandler();                     /* sets the pending bit */
    fake_now += service_delay_us;          /* when the logic gets to run */
    if (tdiff(fake_now, t) > 0) t = fake_now;
    drain();
  }
  fake_now = t;
  drain();
}

static void sense(char ch, uint32_t t)
{
  run_to(t);
  link_on_event(ch, t);
  drain();
}

static void start(pace_mode_t mode, uint32_t start_time)
{
  memset(&fake_tim2, 0, sizeof fake_tim2);
  nmk = 0;
  service_delay_us = 0;
  t0 = fake_now = start_time;
  pacer_init();
  pacer_cfg_t c = { mode, 60, 250, 85, 180, 250, 120 };
  pacer_set_cfg(&c);
  drain();
  nmk = 0;
}

static int count(const char *k)
{
  int n = 0;
  for (int i = 0; i < nmk; i++) n += !strcmp(mk[i].kind, k);
  return n;
}

static int nth(const char *k, int n)     /* index of the n-th marker of kind k */
{
  for (int i = 0; i < nmk; i++)
    if (!strcmp(mk[i].kind, k) && n-- == 0) return i;
  return -1;
}

static double ms_between(int i, int j) { return tdiff(mk[j].t, mk[i].t) / 1000.0; }

/* ---------------------------------------------------------------- VVI */

static void vvi_paces_at_lower_rate(void)
{
  start(PACE_VVI, 1000);
  run_to(T(5500));
  CHECK(count("VP") == 5, "%d paces in 5.5 s, expected 5", count("VP"));
  for (int i = 0; i + 1 < count("VP"); i++) {
    double d = ms_between(nth("VP", i), nth("VP", i + 1));
    CHECK(d == 1000.0, "pace interval %.3f ms", d);
  }
  CHECK(mk[nth("VP", 0)].extra == 0, "pace error %u us", mk[nth("VP", 0)].extra);
}

static void vvi_inhibited_by_faster_heart(void)
{
  start(PACE_VVI, 1000);
  for (int i = 1; i <= 10; i++) sense('V', T(750.0 * i));
  run_to(T(7600));
  CHECK(count("VP") == 0, "%d paces with the heart at 80 bpm", count("VP"));
  CHECK(count("VS") == 10, "%d senses", count("VS"));
}

static void vvi_sense_restarts_interval(void)
{
  start(PACE_VVI, 1000);
  sense('V', T(500));
  run_to(T(1600));
  int p = nth("VP", 0);
  CHECK(p >= 0 && mk[p].t == T(1500), "pace at %.3f ms, expected 1500", p >= 0 ? (mk[p].t - t0) / 1000.0 : -1);
}

static void vvi_refractory_sense_ignored(void)
{
  start(PACE_VVI, 1000);
  run_to(T(1000));                         /* pace at 1000 */
  sense('V', T(1100));                     /* 100 ms later: inside VRP */
  run_to(T(2100));
  CHECK(count("VR") == 1 && count("VS") == 0, "VR=%d VS=%d", count("VR"), count("VS"));
  CHECK(nth("VP", 1) >= 0 && mk[nth("VP", 1)].t == T(2000), "second pace not at 2000 ms");
}

/* The super-loop case: the timer came due while the loop was busy, and a
 * natural beat arrived in between. Handling the timestamped sense first must
 * cancel the pace (no pace on top of a natural beat). */
static void late_service_sense_wins(void)
{
  start(PACE_VVI, 1000);
  run_to(T(999));
  fake_now = T(1000);                      /* deadline passes...            */
  fake_tim2.SR |= TIM_SR_CC1IF;
  TIM2_IRQHandler();
  link_on_event('V', T(1010));             /* ...a beat comes at 1010...    */
  fake_now = T(1060);                      /* ...logic runs 60 ms late      */
  drain();
  CHECK(count("VP") == 0, "paced on top of a natural beat");
  CHECK(count("VS") == 1 && mk[nth("VS", 0)].extra == 50000, "sense latency %u us", nth("VS", 0) >= 0 ? mk[nth("VS", 0)].extra : 0);
  run_to(T(2020));
  CHECK(nth("VP", 0) >= 0 && mk[nth("VP", 0)].t == T(2010), "next pace not 1000 ms after the beat");
}

static void late_service_reports_error(void)
{
  start(PACE_VVI, 1000);
  service_delay_us = 37000;                /* every pace serviced 37 ms late */
  run_to(T(1100));
  int p = nth("VP", 0);
  CHECK(p >= 0 && mk[p].extra == 37000, "reported pace error %u us", p >= 0 ? mk[p].extra : 0);
}

static void timer_wraparound(void)
{
  start(PACE_VVI, 0xFFFFFFFFu - 2500000u);  /* counter wraps 2.5 s in */
  run_to(T(5500));
  CHECK(count("VP") == 5, "%d paces across the wrap", count("VP"));
  for (int i = 0; i + 1 < count("VP"); i++) {
    double d = ms_between(nth("VP", i), nth("VP", i + 1));
    CHECK(d == 1000.0, "interval %.3f ms across the wrap", d);
  }
}

static void magnet_fixed_rate(void)
{
  start(PACE_VVI, 1000);
  pacer_set_magnet(1);
  drain();
  for (int i = 1; i <= 8; i++) sense('V', T(600.0 * i));
  run_to(T(5000));
  int n = count("VP");
  CHECK(n >= 6, "%d paces in magnet mode", n);
  for (int i = 0; i + 1 < n; i++) {
    double d = ms_between(nth("VP", i), nth("VP", i + 1));
    CHECK(d > 705.8 && d < 706.0, "magnet interval %.3f ms", d);
  }
}

static void reconfig_after_long_gap_does_not_pace_at_once(void)
{
  start(PACE_OFF, 1000);
  run_to(T(60000));                        /* a minute with pacing off */
  pacer_cfg_t c; pacer_get_cfg(&c); c.mode = PACE_VVI; pacer_set_cfg(&c);
  drain();
  CHECK(count("VP") == 0, "paced immediately after being switched on");
  run_to(T(61001));
  CHECK(count("VP") == 1 && mk[nth("VP", 0)].t == T(61000), "first pace not one interval after switch-on");
}

/* ---------------------------------------------------------------- DDD */

static void ddd_no_heart_paces_both(void)
{
  start(PACE_DDD, 1000);
  run_to(T(4100));
  int a0 = nth("AP", 0), v0 = nth("VP", 0), a1 = nth("AP", 1);
  CHECK(a0 >= 0 && v0 >= 0 && a1 >= 0, "missing paces AP=%d VP=%d", count("AP"), count("VP"));
  if (a0 >= 0 && v0 >= 0) CHECK(ms_between(a0, v0) == 180.0, "AV delay %.3f ms", ms_between(a0, v0));
  if (a0 >= 0 && a1 >= 0) CHECK(ms_between(a0, a1) == 1000.0, "A-A %.3f ms", ms_between(a0, a1));
}

static void ddd_tracks_atrium(void)
{
  start(PACE_DDD, 1000);
  for (int i = 1; i <= 6; i++) sense('A', T(750.0 * i));     /* atria at 80 */
  run_to(T(4800));
  CHECK(count("AS") == 6 && count("AP") == 0, "AS=%d AP=%d", count("AS"), count("AP"));
  for (int i = 0; i < count("AS"); i++) {
    int a = nth("AS", i), v = nth("VP", i);
    CHECK(v >= 0 && ms_between(a, v) == 180.0, "beat %d: A->V %.3f ms", i, v >= 0 ? ms_between(a, v) : -1);
  }
}

static void ddd_conducted_beat_inhibits_v(void)
{
  start(PACE_DDD, 1000);
  for (int i = 0; i < 4; i++) {           /* atria at 75 bpm, before any atrial pace is due */
    sense('A', T(500 + 800.0 * i));
    sense('V', T(500 + 800.0 * i + 160));  /* own conduction, PR 160 < AVD 180 */
  }
  run_to(T(3300));
  CHECK(count("VP") == 0 && count("VS") == 4, "VP=%d VS=%d", count("VP"), count("VS"));
}

static void ddd_pvarp_ignores_early_atrial(void)
{
  start(PACE_DDD, 1000);
  sense('A', T(500));
  run_to(T(700));                          /* VP at 680 */
  sense('A', T(880));                      /* 200 ms after VP: in PVARP */
  CHECK(count("AR") == 1, "AR=%d", count("AR"));
  run_to(T(1600));
  int ap = nth("AP", 0);                   /* next atrial pace: 680 + 1000 - 180 */
  CHECK(ap >= 0 && mk[ap].t == T(1500), "AP at %.3f, expected 1500", ap >= 0 ? (mk[ap].t - t0) / 1000.0 : -1);
}

static void ddd_upper_rate_limit(void)
{
  start(PACE_DDD, 1000);
  for (int i = 1; i <= 20; i++) sense('A', T(461.5 * i));   /* atria at 130 */
  run_to(T(9500));
  int n = count("VP");
  CHECK(n >= 10, "only %d ventricular paces", n);
  for (int i = 0; i + 1 < n; i++) {
    double d = ms_between(nth("VP", i), nth("VP", i + 1));
    CHECK(d >= 500.0, "V-V %.3f ms is under the 500 ms upper-rate interval", d);
  }
}

static void ddd_sense_order_in_one_service(void)
{
  /* Super-loop case: V then A both pending in one service call. The V must be
     handled first, which puts the A into PVARP (ignored), not tracked. */
  start(PACE_DDD, 1000);
  run_to(T(200));
  link_on_event('V', T(300));
  link_on_event('A', T(350));
  fake_now = T(420);
  drain();
  CHECK(nth("VS", 0) >= 0 && nth("AR", 0) > nth("VS", 0), "order wrong: VS=%d AR=%d AS=%d",
        count("VS"), count("AR"), count("AS"));
}

int main(void)
{
  void (*tests[])(void) = {
    vvi_paces_at_lower_rate, vvi_inhibited_by_faster_heart, vvi_sense_restarts_interval,
    vvi_refractory_sense_ignored, late_service_sense_wins, late_service_reports_error,
    timer_wraparound, magnet_fixed_rate, reconfig_after_long_gap_does_not_pace_at_once,
    ddd_no_heart_paces_both, ddd_tracks_atrium, ddd_conducted_beat_inhibits_v,
    ddd_pvarp_ignores_early_atrial, ddd_upper_rate_limit, ddd_sense_order_in_one_service,
  };
  int n = (int)(sizeof tests / sizeof tests[0]);
  int failed_tests = 0;
  for (int i = 0; i < n; i++) {
    int before = fails;
    tests[i]();
    failed_tests += fails != before;
  }
  printf("%d/%d pacer tests passed (%d checks, %d failed)\n", n - failed_tests, n, checks, fails);
  return fails ? 1 : 0;
}
