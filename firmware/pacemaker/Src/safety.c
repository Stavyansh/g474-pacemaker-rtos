/*
 * safety.c - watchdog, reset cause, CPU/stack report, fault reports.
 * Written for this project.
 */
#include "safety.h"
#include "main.h"
#include "FreeRTOS.h"
#include "task.h"
#include "link.h"
#include <stdio.h>
#include <string.h>

/* ------------------------------------------------------------ reset cause */

const char *safety_reset_cause(void)
{
  static const char *cause;
  if (cause) return cause;
  uint32_t csr = RCC->CSR;
  if      (csr & RCC_CSR_IWDGRSTF) cause = "watchdog";
  else if (csr & RCC_CSR_SFTRSTF)  cause = "software";
  else if (csr & RCC_CSR_BORRSTF)  cause = "power-on";
  else if (csr & RCC_CSR_PINRSTF)  cause = "reset-pin";
  else                             cause = "other";
  RCC->CSR |= RCC_CSR_RMVF;
  return cause;
}

/* --------------------------------------------------------- hardware watchdog */

void iwdg_start(void)
{
  /* LSI ~32 kHz / 64 = 500 Hz; reload 2000 -> about 4 s. Once started it
   * cannot be stopped: only a kick or a reset ends a countdown. */
  IWDG->KR = 0xCCCC;                       /* start (also turns on the LSI) */
  IWDG->KR = 0x5555;                       /* unlock PR/RLR */
  IWDG->PR = 4;                            /* /64 */
  IWDG->RLR = IWDG_TIMEOUT_MS / 2u;
  while (IWDG->SR) {}
  IWDG->KR = 0xAAAA;
}

void iwdg_kick(void) { IWDG->KR = 0xAAAA; }

/* -------------------------------------------------------- CPU per task */

#define MAX_TASKS 12

/* Buffers are static (not on the caller's stack): only the telemetry task,
 * or the super-loop while telemetry is suspended, ever calls this. */
void cpu_report(void)
{
  static uint32_t prev_run[MAX_TASKS + 1], prev_total;
  static TaskStatus_t ts[MAX_TASKS];
  static char line[240], sline[240];
  uint32_t total;
  UBaseType_t n = uxTaskGetSystemState(ts, MAX_TASKS, &total);
  uint32_t dt = total - prev_total;
  prev_total = total;
  if (!dt) return;

  /* FreeRTOS adds run time to a task only when it is switched out, so the
   * task running now (the caller) is missing its latest stretch. Give it the
   * time nobody else accounts for; this matters in super-loop mode, where the
   * loop task is never switched out at all. */
  static uint32_t d_of[MAX_TASKS];
  uint32_t sum = 0;
  for (UBaseType_t i = 0; i < n; i++) {
    UBaseType_t id = ts[i].xTaskNumber;
    uint32_t run = ts[i].ulRunTimeCounter;
    d_of[i] = (id <= MAX_TASKS) ? run - prev_run[id] : 0;
    if (id <= MAX_TASKS) prev_run[id] = run;
    sum += d_of[i];
  }
  for (UBaseType_t i = 0; i < n; i++)
    if (ts[i].eCurrentState == eRunning && sum < dt) d_of[i] += dt - sum;

  int len = snprintf(line, sizeof line, "C %lu", (unsigned long)dt);
  int slen = snprintf(sline, sizeof sline, "S");
  for (UBaseType_t i = 0; i < n; i++) {
    uint32_t d = d_of[i];
    uint32_t permille = (uint32_t)((uint64_t)d * 1000u / dt);
    if (permille > 1000u) permille = 1000u;
    len += snprintf(line + len, sizeof line - (size_t)len, " %s=%lu",
                    ts[i].pcTaskName, (unsigned long)permille);
    slen += snprintf(sline + slen, sizeof sline - (size_t)slen, " %s=%u",
                     ts[i].pcTaskName, (unsigned)ts[i].usStackHighWaterMark);
    if (len >= (int)sizeof line - 32 || slen >= (int)sizeof sline - 32) break;
  }
  line[len++] = '\n';
  sline[slen++] = '\n';
  link_write(line, (size_t)len);
  link_write(sline, (size_t)slen);

  /* Task numbers -> names, for the context-switch trace ("K" lines). */
  int nlen = snprintf(sline, sizeof sline, "N");
  for (UBaseType_t i = 0; i < n && nlen < (int)sizeof sline - 24; i++)
    nlen += snprintf(sline + nlen, sizeof sline - (size_t)nlen, " %u=%s",
                     (unsigned)ts[i].xTaskNumber, ts[i].pcTaskName);
  sline[nlen++] = '\n';
  link_write(sline, (size_t)nlen);

  /* Task numbers -> priority and state (X running, R ready, B blocked, S suspended, D deleted),
     for the monitor's priority view. The trace has every change; this seeds tasks that have
     been asleep since before the monitor started listening. */
  static const char st_ch[] = { 'X', 'R', 'B', 'S', 'D', '?' };
  nlen = snprintf(sline, sizeof sline, "P");
  for (UBaseType_t i = 0; i < n && nlen < (int)sizeof sline - 12; i++)
    nlen += snprintf(sline + nlen, sizeof sline - (size_t)nlen, " %u=%u%c",
                     (unsigned)ts[i].xTaskNumber, (unsigned)ts[i].uxCurrentPriority,
                     st_ch[ts[i].eCurrentState <= eDeleted ? ts[i].eCurrentState : 5]);
  sline[nlen++] = '\n';
  link_write(sline, (size_t)nlen);
}

/* ---------------------------------------------------------- fault reports */

void fault_print(const char *msg)
{
  while (*msg) {
    while (!(USART2->ISR & USART_ISR_TXE_TXFNF)) {}
    USART2->TDR = (uint8_t)*msg++;
  }
  while (!(USART2->ISR & USART_ISR_TC)) {}
}

/* Stack overflow: report, then stop. The watchdog resets the chip. */
void vApplicationStackOverflowHook(TaskHandle_t t, char *name)
{
  (void)t;
  __disable_irq();
  fault_print("\nF stack-overflow ");
  fault_print(name);
  fault_print("\n");
  for (;;) {}
}

/* Called from HardFault_Handler with the stacked registers. */
void hardfault_report(uint32_t *frame)
{
  char buf[80];
  snprintf(buf, sizeof buf, "\nF hardfault pc=0x%08lx lr=0x%08lx cfsr=0x%08lx\n",
           (unsigned long)frame[6], (unsigned long)frame[5], (unsigned long)SCB->CFSR);
  fault_print(buf);
  for (;;) {}
}
