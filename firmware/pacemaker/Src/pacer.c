/*
 * pacer.c - pacemaker timing logic. Written for this project.
 *
 * VVI: sense the ventricle, inhibit on a natural beat, pace if no beat arrives
 *      within the lower-rate interval (LRI). Beats inside the ventricular
 *      refractory period (VRP) after the last beat are ignored.
 * DDD: sense and pace both chambers. After a ventricular event the device waits
 *      LRI - AV delay for the atrium (paces it if silent), then waits the AV
 *      delay for the ventricle (paces it if silent). A sensed atrial beat is
 *      "tracked": the ventricle follows it after the AV delay, but never faster
 *      than the upper rate. Atrial senses in the PVARP after a ventricular
 *      event are ignored (they are echoes, not real atrial beats).
 * VOO: fixed-rate ventricular pacing that ignores the heart (magnet mode).
 *
 * Timing: one TIM2 compare (1 us resolution) fires at the next deadline. The
 * interrupt only sets a pending bit; the pace itself is delivered by
 * pacer_service(), so its punctuality depends on how soon the scheduler (or
 * the super-loop) gets to run it. That delay is what this project measures.
 */
#include "pacer.h"
#include "link.h"
#include "main.h"
#include "FreeRTOS.h"   /* interrupt priority limits */

#define LED_PULSE_US 30000u            /* visible LED flash per pace */

volatile uint32_t pacer_pending;

static pacer_cfg_t   cfg = { PACE_VVI, 60, 250, 85, 180, 250, 120 };
static pacer_stats_t st;
static void        (*notify)(void);
static volatile uint32_t sense_v_t, sense_a_t;   /* latest sense times (ISR) */
static volatile int  magnet;
static uint32_t      last_v, last_a;   /* last events, sensed or paced */
static enum { PH_VA, PH_AV } phase;    /* DDD: waiting for atrium / ventricle */
static uint32_t      deadline;
static char          deadline_kind;    /* 'A' or 'V' */
static int           armed;

static inline int32_t tdiff(uint32_t a, uint32_t b) { return (int32_t)(a - b); }

static void raise(uint32_t ev)
{
  __atomic_fetch_or(&pacer_pending, ev, __ATOMIC_RELAXED);
  if (notify) notify();
}

/* Called from the USART2 RX interrupt for every event byte. */
void link_on_event(char ev, uint32_t t_us)
{
  if (ev == 'V')      { sense_v_t = t_us; raise(PEV_SENSE_V); }
  else if (ev == 'A') { sense_a_t = t_us; raise(PEV_SENSE_A); }
}

static void arm(char kind, uint32_t when)
{
  deadline = when;
  deadline_kind = kind;
  armed = 1;
  TIM2->CCR1 = when;
  TIM2->SR = ~TIM_SR_CC1IF;
  TIM2->DIER |= TIM_DIER_CC1IE;
  /* Already late (e.g. the super-loop got here after the deadline)? */
  if (tdiff(us_now(), when) >= 0) raise(PEV_TIMER);
}

static void disarm(void)
{
  armed = 0;
  TIM2->DIER &= ~TIM_DIER_CC1IE;
}

static uint32_t interval_us(uint16_t bpm) { return 60000000u / (bpm ? bpm : 1u); }
static int fixed_rate(void) { return magnet || cfg.mode == PACE_VOO; }

static void reschedule(void)
{
  if (cfg.mode == PACE_OFF && !magnet) { disarm(); return; }
  if (fixed_rate()) { arm('V', last_v + interval_us(cfg.magnet_rate_bpm)); return; }
  uint32_t lri = interval_us(cfg.lower_rate_bpm);
  if (cfg.mode == PACE_VVI) { arm('V', last_v + lri); return; }
  /* DDD */
  uint32_t avd = cfg.av_delay_ms * 1000u;
  if (phase == PH_VA) {
    arm('A', last_v + lri - avd);
  } else {
    uint32_t v = last_a + avd, url = last_v + interval_us(cfg.upper_rate_bpm);
    arm('V', tdiff(url, v) > 0 ? url : v);   /* upper rate limit */
  }
}

static void pulse_led(uint32_t now)
{
  BSP_LED_On(LED2);
  TIM2->CCR2 = now + LED_PULSE_US;
  TIM2->SR = ~TIM_SR_CC2IF;
  TIM2->DIER |= TIM_DIER_CC2IE;
}

static void deliver_pace(uint32_t now)
{
  uint32_t err = (uint32_t)tdiff(now, deadline);
  char ch = deadline_kind;
  pulse_led(now);
  link_printf("M %cP %lu %lu\n", ch, (unsigned long)now, (unsigned long)err);
  st.pace_err_last_us = err;
  if (err > st.pace_err_max_us) st.pace_err_max_us = err;
  if (ch == 'A') { st.apaces++; last_a = now; phase = PH_AV; }
  else           { st.paces++;  last_v = now; phase = PH_VA; }
}

static void note_latency(uint32_t lat)
{
  st.sense_lat_last_us = lat;
  if (lat > st.sense_lat_max_us) st.sense_lat_max_us = lat;
}

static void sense_v(uint32_t t)
{
  uint32_t lat = (uint32_t)tdiff(us_now(), t);
  note_latency(lat);
  if (tdiff(t, last_v) < (int32_t)cfg.vrp_ms * 1000) {
    st.refractory_senses++;
    link_printf("M VR %lu %lu\n", (unsigned long)t, (unsigned long)lat);
    return;
  }
  st.senses++;
  link_printf("M VS %lu %lu\n", (unsigned long)t, (unsigned long)lat);
  if (fixed_rate() || cfg.mode == PACE_OFF) return;
  last_v = t;                          /* natural beat: inhibit, restart timing */
  phase = PH_VA;
  reschedule();
}

static void sense_a(uint32_t t)
{
  if (cfg.mode != PACE_DDD || fixed_rate()) return;   /* no atrial lead in use */
  uint32_t lat = (uint32_t)tdiff(us_now(), t);
  note_latency(lat);
  if (tdiff(t, last_v) < (int32_t)cfg.pvarp_ms * 1000 || phase == PH_AV) {
    link_printf("M AR %lu %lu\n", (unsigned long)t, (unsigned long)lat);
    return;
  }
  st.asenses++;
  link_printf("M AS %lu %lu\n", (unsigned long)t, (unsigned long)lat);
  last_a = t;                          /* track it: ventricle follows after AVD */
  phase = PH_AV;
  reschedule();
}

void pacer_service(void)
{
  uint32_t ev = __atomic_exchange_n(&pacer_pending, 0u, __ATOMIC_RELAXED);

  /* Senses first, in the order they happened, then any due pace. */
  if ((ev & PEV_SENSE_A) && (ev & PEV_SENSE_V) && tdiff(sense_v_t, sense_a_t) < 0) {
    sense_v(sense_v_t); sense_a(sense_a_t);
  } else {
    if (ev & PEV_SENSE_A) sense_a(sense_a_t);
    if (ev & PEV_SENSE_V) sense_v(sense_v_t);
  }

  if (ev & PEV_RECONFIG) {
    static int shown_magnet = -1;
    if (magnet != shown_magnet) { shown_magnet = magnet; link_printf("I magnet %d\n", magnet); }
    /* Reprogrammed after a long gap: start a fresh cycle instead of pacing
       at once for a deadline that passed long ago. */
    uint32_t lri = interval_us(fixed_rate() ? cfg.magnet_rate_bpm : cfg.lower_rate_bpm);
    if (tdiff(us_now(), last_v + lri) > 0) last_v = us_now();
    phase = PH_VA;
    reschedule();
  }

  if ((ev & PEV_TIMER) && armed) {
    uint32_t now = us_now();
    if (tdiff(now, deadline) >= 0) {   /* still due after any sense above */
      deliver_pace(now);
      reschedule();
    }
  }
}

void pacer_init(void)
{
  /* TIM2 already free-runs at 1 MHz (timebase_init). Add compare interrupts. */
  TIM2->CCMR1 = 0;                     /* CC1, CC2: frozen output compare */
  TIM2->DIER = 0;
  HAL_NVIC_SetPriority(TIM2_IRQn, configLIBRARY_MAX_SYSCALL_INTERRUPT_PRIORITY, 0);
  HAL_NVIC_EnableIRQ(TIM2_IRQn);

  BSP_PB_Init(BUTTON_USER, BUTTON_MODE_EXTI);
  HAL_NVIC_SetPriority(EXTI15_10_IRQn, configLIBRARY_MAX_SYSCALL_INTERRUPT_PRIORITY + 1, 0);

  /* Known state (also lets host unit tests start each case clean). */
  pacer_stats_t z = {0};
  st = z;
  pacer_pending = 0;
  magnet = 0;
  armed = 0;
  phase = PH_VA;
  last_v = last_a = us_now();
  raise(PEV_RECONFIG);
}

void pacer_set_notify(void (*fn)(void)) { notify = fn; }

void TIM2_IRQHandler(void)
{
  uint32_t sr = TIM2->SR & TIM2->DIER;
  if (sr & TIM_SR_CC1IF) {
    TIM2->SR = ~TIM_SR_CC1IF;
    TIM2->DIER &= ~TIM_DIER_CC1IE;
    raise(PEV_TIMER);
  }
  if (sr & TIM_SR_CC2IF) {             /* end of the LED flash */
    TIM2->SR = ~TIM_SR_CC2IF;
    TIM2->DIER &= ~TIM_DIER_CC2IE;
    BSP_LED_Off(LED2);
  }
}

/* B1 = magnet: toggles fixed-rate pacing, like holding a magnet over the device. */
void EXTI15_10_IRQHandler(void) { BSP_PB_IRQHandler(BUTTON_USER); }

void BSP_PB_Callback(Button_TypeDef b)
{
  static uint32_t last_press;
  uint32_t now = us_now();
  if (b != BUTTON_USER || tdiff(now, last_press) < 300000) return;   /* debounce */
  last_press = now;
  magnet = !magnet;
  raise(PEV_RECONFIG);
}

const char *pacer_mode_name(pace_mode_t m)
{
  switch (m) {
  case PACE_VVI: return "vvi";
  case PACE_DDD: return "ddd";
  case PACE_VOO: return "voo";
  default:       return "off";
  }
}

void pacer_set_magnet(int on) { magnet = on; raise(PEV_RECONFIG); }
int  pacer_magnet(void) { return magnet; }
void pacer_get_cfg(pacer_cfg_t *c)
{
  uint32_t pm = __get_PRIMASK(); __disable_irq(); *c = cfg; __set_PRIMASK(pm);
}
void pacer_set_cfg(const pacer_cfg_t *c)
{
  uint32_t pm = __get_PRIMASK(); __disable_irq(); cfg = *c; __set_PRIMASK(pm);
  raise(PEV_RECONFIG);
}
void pacer_get_stats(pacer_stats_t *s) { *s = st; }
void pacer_reset_stats(void) { pacer_stats_t z = {0}; st = z; }
