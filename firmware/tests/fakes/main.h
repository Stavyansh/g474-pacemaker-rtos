/* Host-test stand-in for main.h: just the hardware bits pacer.c touches. */
#ifndef FAKE_MAIN_H
#define FAKE_MAIN_H
#include <stdint.h>

typedef struct { volatile uint32_t CCMR1, DIER, SR, CCR1, CCR2; } FakeTim;
extern FakeTim fake_tim2;
#define TIM2 (&fake_tim2)
#define TIM_SR_CC1IF   (1u << 1)
#define TIM_SR_CC2IF   (1u << 2)
#define TIM_DIER_CC1IE (1u << 1)
#define TIM_DIER_CC2IE (1u << 2)

typedef enum { TIM2_IRQn, EXTI15_10_IRQn } IRQn_Type;
static inline void HAL_NVIC_SetPriority(IRQn_Type i, uint32_t p, uint32_t s) { (void)i; (void)p; (void)s; }
static inline void HAL_NVIC_EnableIRQ(IRQn_Type i) { (void)i; }

typedef enum { LED2 } Led_TypeDef;
typedef enum { BUTTON_USER } Button_TypeDef;
typedef enum { BUTTON_MODE_EXTI } ButtonMode_TypeDef;
extern int fake_led;
static inline void BSP_LED_On(Led_TypeDef l)  { (void)l; fake_led = 1; }
static inline void BSP_LED_Off(Led_TypeDef l) { (void)l; fake_led = 0; }
static inline int32_t BSP_PB_Init(Button_TypeDef b, ButtonMode_TypeDef m) { (void)b; (void)m; return 0; }
static inline void BSP_PB_IRQHandler(Button_TypeDef b) { (void)b; }

static inline uint32_t __get_PRIMASK(void) { return 0; }
static inline void __set_PRIMASK(uint32_t v) { (void)v; }
static inline void __disable_irq(void) {}
#endif
