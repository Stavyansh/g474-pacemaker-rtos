/*
 * link.h - serial link to the PC over the ST-LINK virtual COM port (USART2).
 *
 * PC -> board
 *   single byte 'A' / 'V' : the simulated heart's atrium / ventricle just beat.
 *                           Timestamped inside the RX interrupt.
 *   "#...\n"              : a command line for the programmer task.
 * Board -> PC
 *   text lines, written through a non-blocking interrupt-driven ring buffer.
 */
#ifndef LINK_H
#define LINK_H

#include <stdint.h>
#include <stddef.h>

#define LINK_BAUD        921600u
#define LINK_LINE_MAX    48u

typedef struct {
  char text[LINK_LINE_MAX];   /* without the leading '#' and trailing newline */
} link_line_t;

/* Free-running 1 MHz, 32-bit timestamp from TIM2 (wraps after ~71 minutes). */
static inline uint32_t us_now(void) { return *(volatile uint32_t *)0x40000024u; /* TIM2->CNT */ }

void     timebase_init(void);
void     link_init(void);                 /* call after the FreeRTOS objects exist */
int      link_get_line(link_line_t *out, uint32_t wait_ms);
void     link_write(const char *s, size_t n);
void     link_printf(const char *fmt, ...) __attribute__((format(printf, 1, 2)));
uint32_t link_tx_dropped(void);

/* Called from the USART2 interrupt for every event byte ('A', 'V', ...).
 * Weak default does nothing; the pacing code overrides it. */
void link_on_event(char ev, uint32_t t_us);

#endif
