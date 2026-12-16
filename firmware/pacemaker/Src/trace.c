/*
 * trace.c - context-switch trace. Written for this project.
 *
 * FreeRTOS calls trace_switch_in() from its scheduler each time a task starts
 * running (traceTASK_SWITCHED_IN in FreeRTOSConfig.h). Each entry is the 1 us
 * timestamp and the task's number. One producer (the scheduler) and one
 * consumer (trace_drain) share a ring buffer without locks.
 *
 * Output: "K <t_first> id:dt id:dt ...", dt in us since the previous entry.
 * Task numbers are mapped to names by the "N" line from cpu_report().
 */
#include "trace.h"
#include "FreeRTOS.h"
#include "task.h"
#include "link.h"
#include <stdio.h>

#define TR_N 1024u                       /* power of two */

static struct { uint32_t t; uint8_t id; } ring[TR_N];
static volatile uint32_t head, tail, drops;

void trace_switch_in(unsigned long task_id)
{
  uint32_t h = head, n = (h + 1u) & (TR_N - 1u);
  if (n == tail) { drops++; return; }
  ring[h].t = us_now();
  ring[h].id = (uint8_t)task_id;
  __asm volatile("" ::: "memory");       /* entry written before head moves */
  head = n;
}

void trace_step(unsigned long step)
{
  /* The scheduler hook writes the same ring; masking PendSV keeps one writer at a time. */
  taskENTER_CRITICAL();
  trace_switch_in(step);
  taskEXIT_CRITICAL();
}

void trace_drain(void)
{
  static char line[220];
  while (tail != head) {
    uint32_t t = tail, prev = ring[t].t;
    int len = snprintf(line, sizeof line, "K %lu", (unsigned long)prev);
    while (t != head && len < (int)sizeof line - 24) {
      len += snprintf(line + len, sizeof line - (size_t)len, " %u:%lu",
                      ring[t].id, (unsigned long)(ring[t].t - prev));
      prev = ring[t].t;
      t = (t + 1u) & (TR_N - 1u);
    }
    if (drops) { len += snprintf(line + len, sizeof line - (size_t)len, " d%lu", (unsigned long)drops); drops = 0; }
    line[len++] = '\n';
    link_write(line, (size_t)len);
    tail = t;
  }
}
