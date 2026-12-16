/*
 * trace.c - scheduler trace. Written for this project.
 *
 * FreeRTOS calls in here through its trace hooks (FreeRTOSConfig.h): when a
 * task starts running, becomes ready, blocks (on a delay, a notification, the
 * command queue, or suspension), when a task is notified, and when the command
 * queue fills or empties. Each entry is the 1 us timestamp, the event kind, a
 * task number and one argument.
 *
 * Writers run in the scheduler, in interrupts and in tasks, so each write masks
 * the interrupts FreeRTOS may use (BASEPRI): one writer at a time. The single
 * reader (trace_drain) only moves the tail.
 *
 * Output: "K <t_first> tok tok ...", each token ending in ":dt" (us since the
 * previous entry):  id:dt  = task id starts running
 *                   R<id>.0:dt = ready   B<id>.<why>:dt = blocks (why: 'd' 'n' 'q' 's')
 *                   G<id>.<src>:dt = notified by interrupt <src> (exception number, 0 = a task)
 *                   Q<n>.<q>:dt / F<n>.<q>:dt = queue <q> now holds n / was full
 * Task numbers are mapped to names by the "N" line from cpu_report().
 */
#include "trace.h"
#include "FreeRTOS.h"
#include "task.h"
#include "link.h"
#include "main.h"
#include <stdio.h>

#define TR_N 1024u                       /* power of two */

static struct { uint32_t t; uint8_t kind, id, arg; } ring[TR_N];
static volatile uint32_t head, tail, drops;

void trace_event(unsigned kind, unsigned long task_id, unsigned long arg)
{
  UBaseType_t mask = portSET_INTERRUPT_MASK_FROM_ISR();   /* nests: restores the caller's level */
  if (kind == TR_GIVE)
    arg = __get_IPSR();                                   /* which interrupt, or 0 for a task */
  uint32_t h = head, n = (h + 1u) & (TR_N - 1u);
  if (n == tail) {
    drops++;
  } else {
    ring[h].t = us_now();
    ring[h].kind = (uint8_t)kind;
    ring[h].id = (uint8_t)task_id;
    ring[h].arg = (uint8_t)arg;
    __asm volatile("" ::: "memory");     /* entry written before head moves */
    head = n;
  }
  portCLEAR_INTERRUPT_MASK_FROM_ISR(mask);
}

void trace_switch_in(unsigned long task_id) { trace_event(TR_SWITCH, task_id, 0); }

void trace_step(unsigned long step) { trace_event(TR_SWITCH, step, 0); }

void trace_drain(void)
{
  static char line[220];
  while (tail != head) {
    uint32_t t = tail, prev = ring[t].t;
    int len = snprintf(line, sizeof line, "K %lu", (unsigned long)prev);
    while (t != head && len < (int)sizeof line - 28) {
      unsigned long dt = (unsigned long)(ring[t].t - prev);
      if (ring[t].kind == TR_SWITCH)
        len += snprintf(line + len, sizeof line - (size_t)len, " %u:%lu", ring[t].id, dt);
      else
        len += snprintf(line + len, sizeof line - (size_t)len, " %c%u.%u:%lu",
                        ring[t].kind, ring[t].id, ring[t].arg, dt);
      prev = ring[t].t;
      t = (t + 1u) & (TR_N - 1u);
    }
    if (drops) { len += snprintf(line + len, sizeof line - (size_t)len, " d%lu", (unsigned long)drops); drops = 0; }
    line[len++] = '\n';
    link_write(line, (size_t)len);
    tail = t;
  }
}
