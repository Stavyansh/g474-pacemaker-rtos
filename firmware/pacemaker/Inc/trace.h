/* trace.h - record every context switch (time + task id) for the monitor. */
#ifndef TRACE_H
#define TRACE_H
#include <stdint.h>
void trace_switch_in(unsigned long task_id);   /* called by FreeRTOS on every switch */
void trace_drain(void);                   /* send recorded switches as "K" lines */

/* Super-loop mode has one task, so the scheduler trace would only say "loop".
   The loop marks which of its steps it is running with these ids instead. */
enum { STEP_POLL = 240, STEP_PACE, STEP_TELEM, STEP_DIAG, STEP_UPLOAD, STEP_CMD };
void trace_step(unsigned long step);      /* call from task context only */
#endif
