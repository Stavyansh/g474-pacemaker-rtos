/* trace.h - record scheduler activity (time + task) for the monitor. */
#ifndef TRACE_H
#define TRACE_H
#include <stdint.h>

/* Event kinds. 0 = a task starts running (context switch); the rest come from
   FreeRTOS trace hooks (FreeRTOSConfig.h). */
enum { TR_SWITCH = 0, TR_READY = 'R', TR_BLOCK = 'B', TR_GIVE = 'G', TR_QUEUE = 'Q', TR_QFULL = 'F' };
/* TR_BLOCK reasons */
enum { WAIT_DELAY = 'd', WAIT_NOTIFY = 'n', WAIT_QUEUE = 'q', WAIT_SUSPEND = 's' };

void trace_switch_in(unsigned long task_id);   /* called by FreeRTOS on every switch */
void trace_event(unsigned kind, unsigned long task_id, unsigned long arg);
void trace_drain(void);                   /* send recorded events as "K" lines */

/* Super-loop mode has one task, so the scheduler trace would only say "loop".
   The loop marks which of its steps it is running with these ids instead. */
enum { STEP_POLL = 240, STEP_PACE, STEP_TELEM, STEP_DIAG, STEP_UPLOAD, STEP_CMD };
void trace_step(unsigned long step);      /* call from task context only */
#endif
