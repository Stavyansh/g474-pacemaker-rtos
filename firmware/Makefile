# Command-line firmware build (used by CI): plain arm-none-eabi-gcc, no IDE.
# The STM32CubeIDE project in pacemaker/STM32CubeIDE builds the same sources.
#   make            -> build/pacemaker.elf
#   make WERROR=1   -> treat warnings in this project's own files as errors
CC      := arm-none-eabi-gcc
SIZE    := arm-none-eabi-size
BUILD   := build
CPU     := -mcpu=cortex-m4 -mthumb -mfpu=fpv4-sp-d16 -mfloat-abi=hard
DEFS    := -DUSE_HAL_DRIVER -DSTM32G474xx -DUSE_NUCLEO_64
INCS    := -Ipacemaker/Inc -IDrivers/STM32G4xx_HAL_Driver/Inc -IDrivers/STM32G4xx_HAL_Driver/Inc/Legacy \
           -IDrivers/CMSIS/Device/ST/STM32G4xx/Include -IDrivers/CMSIS/Include -IDrivers/BSP/STM32G4xx_Nucleo \
           -IMiddlewares/Third_Party/FreeRTOS/Source/include \
           -IMiddlewares/Third_Party/FreeRTOS/Source/portable/GCC/ARM_CM4F \
           -IMiddlewares/Third_Party/FreeRTOS/Source/CMSIS_RTOS
CFLAGS  := $(CPU) $(DEFS) $(INCS) -std=gnu11 -Os -g -Wall -ffunction-sections -fdata-sections
LDFLAGS := $(CPU) -Tpacemaker/STM32CubeIDE/STM32G474RETX_FLASH.ld --specs=nano.specs --specs=nosys.specs \
           -Wl,--gc-sections -Wl,-Map=$(BUILD)/pacemaker.map -static -Wl,--start-group -lc -lm -Wl,--end-group

OWN := pacemaker/Src/main.c pacemaker/Src/app.c pacemaker/Src/pacer.c pacemaker/Src/link.c pacemaker/Src/safety.c pacemaker/Src/trace.c

SRCS := \
  pacemaker/Src/app_freertos.c \
  pacemaker/Src/main.c \
  pacemaker/Src/stm32g4xx_hal_msp.c \
  pacemaker/Src/stm32g4xx_hal_timebase_tim.c \
  pacemaker/Src/stm32g4xx_it.c \
  pacemaker/Src/system_stm32g4xx.c \
  Drivers/STM32G4xx_HAL_Driver/Src/stm32g4xx_hal.c \
  Drivers/STM32G4xx_HAL_Driver/Src/stm32g4xx_hal_cortex.c \
  Drivers/STM32G4xx_HAL_Driver/Src/stm32g4xx_hal_dma.c \
  Drivers/STM32G4xx_HAL_Driver/Src/stm32g4xx_hal_dma_ex.c \
  Drivers/STM32G4xx_HAL_Driver/Src/stm32g4xx_hal_exti.c \
  Drivers/STM32G4xx_HAL_Driver/Src/stm32g4xx_hal_flash.c \
  Drivers/STM32G4xx_HAL_Driver/Src/stm32g4xx_hal_flash_ex.c \
  Drivers/STM32G4xx_HAL_Driver/Src/stm32g4xx_hal_flash_ramfunc.c \
  Drivers/STM32G4xx_HAL_Driver/Src/stm32g4xx_hal_gpio.c \
  Drivers/STM32G4xx_HAL_Driver/Src/stm32g4xx_hal_pwr.c \
  Drivers/STM32G4xx_HAL_Driver/Src/stm32g4xx_hal_pwr_ex.c \
  Drivers/STM32G4xx_HAL_Driver/Src/stm32g4xx_hal_rcc.c \
  Drivers/STM32G4xx_HAL_Driver/Src/stm32g4xx_hal_rcc_ex.c \
  Drivers/STM32G4xx_HAL_Driver/Src/stm32g4xx_hal_tim.c \
  Drivers/STM32G4xx_HAL_Driver/Src/stm32g4xx_hal_tim_ex.c \
  Drivers/STM32G4xx_HAL_Driver/Src/stm32g4xx_hal_uart.c \
  Drivers/STM32G4xx_HAL_Driver/Src/stm32g4xx_hal_uart_ex.c \
  Drivers/STM32G4xx_HAL_Driver/Src/stm32g4xx_ll_pwr.c \
  Middlewares/Third_Party/FreeRTOS/Source/event_groups.c \
  Middlewares/Third_Party/FreeRTOS/Source/portable/MemMang/heap_4.c \
  Middlewares/Third_Party/FreeRTOS/Source/list.c \
  Middlewares/Third_Party/FreeRTOS/Source/portable/GCC/ARM_CM4F/port.c \
  Middlewares/Third_Party/FreeRTOS/Source/queue.c \
  Middlewares/Third_Party/FreeRTOS/Source/stream_buffer.c \
  Middlewares/Third_Party/FreeRTOS/Source/tasks.c \
  Middlewares/Third_Party/FreeRTOS/Source/timers.c \
  Drivers/BSP/STM32G4xx_Nucleo/stm32g4xx_nucleo.c \
  pacemaker/Src/link.c \
  pacemaker/Src/pacer.c \
  pacemaker/Src/app.c \
  pacemaker/Src/safety.c \
  pacemaker/Src/trace.c \
  pacemaker/STM32CubeIDE/Application/User/syscalls.c \
  pacemaker/STM32CubeIDE/Application/User/sysmem.c
ASRC := pacemaker/STM32CubeIDE/Application/Startup/startup_stm32g474retx.s

OBJS := $(addprefix $(BUILD)/,$(SRCS:.c=.o) $(ASRC:.s=.o))

$(BUILD)/pacemaker.elf: $(OBJS)
	$(CC) $(OBJS) $(LDFLAGS) -o $@
	$(SIZE) $@

$(BUILD)/%.o: %.c
	@mkdir -p $(dir $@)
	$(CC) $(CFLAGS) $(if $(and $(WERROR),$(filter $<,$(OWN))),-Wextra -Werror) -c $< -o $@

$(BUILD)/%.o: %.s
	@mkdir -p $(dir $@)
	$(CC) $(CPU) -x assembler-with-cpp -c $< -o $@

clean:
	rm -rf $(BUILD)
.PHONY: clean
