/* Host-test stand-in for link.h: fake clock and captured marker lines. */
#ifndef FAKE_LINK_H
#define FAKE_LINK_H
#include <stdint.h>
#include <stddef.h>
extern uint32_t fake_now;
static inline uint32_t us_now(void) { return fake_now; }
void link_printf(const char *fmt, ...) __attribute__((format(printf, 1, 2)));
void link_on_event(char ev, uint32_t t_us);
#endif
