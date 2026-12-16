/*
 * pacer.h - pacemaker timing logic (VVI / DDD / VOO / off).
 *
 * Event sources (interrupts) only set bits in pacer_pending and wake whoever
 * runs the logic: the pace task in RTOS mode, the main loop in super-loop mode.
 * pacer_service() is the same code in both modes.
 */
#ifndef PACER_H
#define PACER_H

#include <stdint.h>

typedef enum { PACE_OFF = 0, PACE_VVI, PACE_DDD, PACE_VOO } pace_mode_t;

#define PEV_SENSE_V   (1u << 0)   /* ventricle beat seen (from the PC heart) */
#define PEV_TIMER     (1u << 1)   /* pacing deadline reached (TIM2 CC1)      */
#define PEV_RECONFIG  (1u << 2)   /* settings changed                        */
#define PEV_SENSE_A   (1u << 3)   /* atrium beat seen                        */

typedef struct {
  pace_mode_t mode;
  uint16_t lower_rate_bpm;    /* pace if the heart is slower than this         */
  uint16_t vrp_ms;            /* ventricular refractory period after a V event */
  uint16_t magnet_rate_bpm;   /* fixed rate while the magnet (B1) is on        */
  uint16_t av_delay_ms;       /* DDD: atrium -> ventricle wait                 */
  uint16_t pvarp_ms;          /* DDD: atrial senses ignored after a V event    */
  uint16_t upper_rate_bpm;    /* DDD: never pace the ventricle faster          */
} pacer_cfg_t;

typedef struct {
  uint32_t paces, senses, refractory_senses;   /* ventricle */
  uint32_t apaces, asenses;                    /* atrium (DDD) */
  uint32_t pace_err_max_us;   /* worst |actual pace - deadline|           */
  uint32_t sense_lat_max_us;  /* worst sense interrupt -> logic handled   */
  uint32_t pace_err_last_us, sense_lat_last_us;
} pacer_stats_t;

extern volatile uint32_t pacer_pending;

void pacer_init(void);                       /* TIM2 CC1 interrupt, LED   */
void pacer_set_notify(void (*fn)(void));     /* called from ISRs on event */
void pacer_service(void);                    /* run the logic for pending events */
void pacer_get_cfg(pacer_cfg_t *c);
void pacer_set_cfg(const pacer_cfg_t *c);
void pacer_set_magnet(int on);
int  pacer_magnet(void);
void pacer_get_stats(pacer_stats_t *s);
void pacer_reset_stats(void);
const char *pacer_mode_name(pace_mode_t m);

#endif
