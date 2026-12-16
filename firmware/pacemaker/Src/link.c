/*
 * link.c - USART2 link to the PC and the TIM2 microsecond timebase.
 * Written for this project (not from the ST example).
 */
#include "link.h"
#include "main.h"
#include "FreeRTOS.h"
#include "queue.h"
#include <stdarg.h>
#include <stdio.h>

#define TX_BUF_SIZE 4096u          /* power of two */

static volatile uint8_t  tx_buf[TX_BUF_SIZE];
static volatile uint32_t tx_head, tx_tail;  /* head: next write, tail: next send */
static volatile uint32_t tx_drops;

static QueueHandle_t line_q;
static link_line_t   rx_line;
static uint32_t      rx_len;
static uint8_t       rx_in_line;

__attribute__((weak)) void link_on_event(char ev, uint32_t t_us) { (void)ev; (void)t_us; }

void timebase_init(void)
{
  __HAL_RCC_TIM2_CLK_ENABLE();
  TIM2->CR1 = 0;
  TIM2->PSC = (SystemCoreClock / 1000000u) - 1u;   /* 170 MHz -> 1 MHz */
  TIM2->ARR = 0xFFFFFFFFu;
  TIM2->EGR = TIM_EGR_UG;                          /* load the prescaler now */
  TIM2->CR1 = TIM_CR1_CEN;
}

void link_init(void)
{
  line_q = xQueueCreate(4, sizeof(link_line_t));
  configASSERT(line_q);
  vQueueSetQueueNumber(line_q, 1);                 /* the monitor's trace knows it as queue 1 */

  /* PA2 = USART2_TX, PA3 = USART2_RX, alternate function 7 */
  __HAL_RCC_GPIOA_CLK_ENABLE();
  __HAL_RCC_USART2_CLK_ENABLE();
  GPIO_InitTypeDef g = {0};
  g.Pin = GPIO_PIN_2 | GPIO_PIN_3;
  g.Mode = GPIO_MODE_AF_PP;
  g.Pull = GPIO_PULLUP;
  g.Speed = GPIO_SPEED_FREQ_HIGH;
  g.Alternate = GPIO_AF7_USART2;
  HAL_GPIO_Init(GPIOA, &g);

  USART2->CR1 = 0;
  USART2->BRR = (HAL_RCC_GetPCLK1Freq() + LINK_BAUD / 2u) / LINK_BAUD;
  USART2->CR1 = USART_CR1_TE | USART_CR1_RE | USART_CR1_RXNEIE_RXFNEIE | USART_CR1_UE;

  /* Priority 5 = the highest one still allowed to call FreeRTOS FromISR APIs. */
  HAL_NVIC_SetPriority(USART2_IRQn, configLIBRARY_MAX_SYSCALL_INTERRUPT_PRIORITY, 0);
  HAL_NVIC_EnableIRQ(USART2_IRQn);
}

int link_get_line(link_line_t *out, uint32_t wait_ms)
{
  return xQueueReceive(line_q, out, pdMS_TO_TICKS(wait_ms)) == pdTRUE;
}

/* Short PRIMASK section: safe before and after the scheduler starts. */
void link_write(const char *s, size_t n)
{
  uint32_t pm = __get_PRIMASK();
  __disable_irq();
  for (size_t i = 0; i < n; i++) {
    uint32_t next = (tx_head + 1u) & (TX_BUF_SIZE - 1u);
    if (next == tx_tail) { tx_drops += (uint32_t)(n - i); break; }
    tx_buf[tx_head] = (uint8_t)s[i];
    tx_head = next;
  }
  USART2->CR1 |= USART_CR1_TXEIE_TXFNFIE;
  __set_PRIMASK(pm);
}

void link_printf(const char *fmt, ...)
{
  char buf[160];
  va_list ap;
  va_start(ap, fmt);
  int n = vsnprintf(buf, sizeof buf, fmt, ap);
  va_end(ap);
  if (n < 0) return;
  if ((size_t)n >= sizeof buf) n = sizeof buf - 1;
  link_write(buf, (size_t)n);
}

uint32_t link_tx_dropped(void) { return tx_drops; }

void USART2_IRQHandler(void)
{
  uint32_t isr = USART2->ISR;
  BaseType_t woken = pdFALSE;

  if (isr & (USART_ISR_ORE | USART_ISR_FE | USART_ISR_NE))
    USART2->ICR = USART_ICR_ORECF | USART_ICR_FECF | USART_ICR_NECF;

  if (isr & USART_ISR_RXNE_RXFNE) {
    uint32_t t = us_now();
    char c = (char)USART2->RDR;
    if (rx_in_line) {
      if (c == '\n' || c == '\r') {
        rx_line.text[rx_len] = '\0';
        xQueueSendFromISR(line_q, &rx_line, &woken);
        rx_in_line = 0;
      } else if (rx_len < LINK_LINE_MAX - 1u) {
        rx_line.text[rx_len++] = c;
      }
    } else if (c == '#') {
      rx_in_line = 1;
      rx_len = 0;
    } else if (c != '\n' && c != '\r') {
      link_on_event(c, t);
    }
  }

  if ((USART2->CR1 & USART_CR1_TXEIE_TXFNFIE) && (isr & USART_ISR_TXE_TXFNF)) {
    if (tx_tail != tx_head) {
      USART2->TDR = tx_buf[tx_tail];
      tx_tail = (tx_tail + 1u) & (TX_BUF_SIZE - 1u);
    } else {
      USART2->CR1 &= ~USART_CR1_TXEIE_TXFNFIE;
    }
  }
  portYIELD_FROM_ISR(woken);
}
