/*
 * safety.h - watchdog, reset cause, CPU/stack report, fault reports.
 */
#ifndef SAFETY_H
#define SAFETY_H

#include <stdint.h>

#define IWDG_TIMEOUT_MS 4000u      /* covers the longest super-loop job (3 s) */

const char *safety_reset_cause(void);   /* read once at boot, then cleared */
void iwdg_start(void);
void iwdg_kick(void);
void cpu_report(void);                  /* "C ..." CPU % per task, "S ..." free stack */
void fault_print(const char *msg);      /* polled UART write, usable with IRQs off */

#endif
