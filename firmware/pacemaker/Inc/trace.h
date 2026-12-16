/* trace.h - record every context switch (time + task id) for the monitor. */
#ifndef TRACE_H
#define TRACE_H
#include <stdint.h>
void trace_switch_in(unsigned long task_id);   /* called by FreeRTOS on every switch */
void trace_drain(void);                   /* send recorded switches as "K" lines */
#endif
