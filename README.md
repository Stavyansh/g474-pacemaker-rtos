# A pacemaker on an STM32, and why it needs an RTOS

![Live demo: the same pacemaker code under FreeRTOS, then as a super-loop](media/demo.gif)

A heart pacemaker has one job that can never be late: if the heart misses a beat, deliver a pulse **on time**. It also has slow jobs, like analysing heart rhythm and sending recorded ECGs to the doctor. This project runs a pacemaker on an STM32G474 with **FreeRTOS**, and shows live what goes wrong when the same code runs without one.

The heart is simulated on the laptop (hardware-in-the-loop). The laptop sends every heartbeat to the board over USB, the board decides when to pace, and a live monitor draws the ECG.

> Not a medical device. A teaching and portfolio project. The heart is a simulation.

## What the demo shows
In the GIF, the patient has **complete heart block**: the upper chambers beat, but the signal never reaches the lower chambers, so the patient depends on the pacemaker. The board is 80 % busy with rhythm analysis the whole time.

1. **FreeRTOS:** the doctor downloads an ECG episode (a 3 s job). The pacing task has the top priority, so it interrupts the download and paces on time.
2. **Super-loop (no RTOS):** the same functions are called one after another in a loop. The download cannot be interrupted, so nothing paces for 2.4 s until the patient's own slow backup rhythm kicks in. In a real patient: dizziness or fainting.

## How it works
```mermaid
flowchart LR
    H[Laptop: simulated heart] -- "heartbeat byte<br/>(A or V)" --> I[USART interrupt<br/>timestamps it, 1 µs]
    I --> P[Pace task<br/>top priority]
    T[TIM2 compare<br/>pacing deadline] --> P
    P -- "pace marker" --> H
    P --> L[LED flashes<br/>on each pace]
    D[Analysis, download,<br/>telemetry tasks<br/>lower priority] -.preempted by.-> P
    M[Monitor task] -- "kicks only if<br/>all tasks alive" --> W[Hardware watchdog]
```

- The **interrupt** only timestamps the beat and wakes the pace task. A **hardware timer** fires at the exact pacing deadline.
- The **pace task** holds the pacemaker logic. It is the same function in both modes; only the scheduling changes.
- The heart model on the laptop judges every pace: captured, wasted (too soon after a beat), or **R-on-T** (inside the T-wave, which can trigger a fatal rhythm).

## Results, measured on a NUCLEO-G474RE
30-second hardware-in-the-loop runs. Times come from the board's own 1 MHz timer.

| Same patient (heart block), same code | FreeRTOS | Super-loop |
|---|---|---|
| Pace timing error, CPU 80 % busy | **12 µs** | 67 ms |
| ... plus two ECG downloads | **10 µs, no pauses** | 190 ms, **2 pauses of 2.4 s** |
| Worst delay before a heartbeat is handled | **13 µs** | 1.2 s |
| A bug hangs the analysis code | **restarted in 1.0 s, pacing unaffected** | no pacing for 5.2 s, then a watchdog reset |

**10-minute soak test (FreeRTOS, DDD, heart block, 80 % load, a download every 30 s):** 801 paces, 100 % in step with the atria, 19/19 downloads finished, worst pace error 21 µs, no pauses, no wasted paces, no reboots, no dropped telemetry, lowest free stack 104 words.

An honest note: because beats are timestamped in the interrupt and handled before any due pace, even the super-loop never paced into a T-wave here. Its failures are **late paces** and **missed paces during long jobs**.

### Pacing modes
| Patient | VVI (one lead, ventricle) | DDD (two leads) |
|---|---|---|
| Complete heart block, atria at 80 | 60 bpm, 33 % in step with the atria | **80 bpm, 100 % in step** |
| Heart block while exercising, atria at 110 | stays at 60 bpm | **follows to 110 bpm** |
| Slow heart (40 bpm) | 76 bpm, fights the heart's own rhythm | paces only the atrium; **0 % ventricular pacing** |
| Normal heart (75 bpm) | stays quiet | stays quiet |
| Atria at 130 | - | ventricle held at the **120 bpm upper limit** (shortest gap 499.3 ms vs 500) |

![DDD pacing in heart block: every atrial beat is sensed and the ventricle follows 180 ms later](media/ddd_block.png)

### The live monitor
Built to be read by someone who has never seen a pacemaker:

- **A verdict at the top**, in one sentence: "The pacemaker is doing its job" or "Problem: the heart went 2.4 s without a beat", with the reason.
- **"Is it working?"**: six checks (no pauses, pulses on time, beats noticed quickly, no pulse at a dangerous moment, no wasted pulses, no freeze or reboot), each with the measured value.
- **The patient's heart**: the ECG, plus what this patient needs and what a working pacemaker should do for them.
- **Inside the board**: a live diagram of how a heartbeat travels through the STM32, and what the CPU did, from the board's own trace.

Under FreeRTOS, the diagram shows the interrupt waking the pacing task, which interrupts whatever lower-priority job is running:

![Monitor under FreeRTOS: all checks green while a download runs; the close-up shows the pacing task interrupting the download for 42 µs](media/monitor_rtos.png)

In super-loop mode it becomes a ring of steps. The board marks which step the loop is in, so you can watch it sit in the 3 s download while a beat waits in the inbox and the pulse goes overdue:

![Monitor in super-loop mode: stuck in the ECG download, pulse overdue, heart paused for 2.4 s, verdict red](media/monitor_loop.png)

The CPU view comes from a context-switch trace (FreeRTOS's `traceTASK_SWITCHED_IN` hook, plus step markers in the super-loop), sent about 75 times a second.

### Safety features
- **Task watchdog:** every task checks in. A hung low-priority task is deleted and restarted; a hung critical task stops the watchdog kicks, so the chip resets in 4 s.
- **Stack overflow check:** caught a real bug during development (a report buffer on a task's stack).
- **CPU time per task** and free stack, reported every second and drawn in the monitor.
- **Magnet mode:** press the blue button for fixed-rate pacing, like a magnet over a real pacemaker during surgery.

## Board tests
| Script | Checks | Result |
|---|---|---|
| `tools/link_check.py` | USB link, timestamps | pass (ping 0.38 ms) |
| `tools/vvi_check.py` | pacing, inhibition, refractory, magnet | 5/5 |
| `tools/safety_check.py` | CPU report, stacks, task restart, watchdog reset | 5/5 |
| `host/hil_run.py` | heart scenarios against the board | all safe under FreeRTOS |
| `firmware/tests/` | pacing logic (the real `pacer.c`) against a fake timer: refractory periods, upper rate, timer wrap, late servicing | 15/15, also in CI |
| `host/test_heart.py` | heart model (no board) | 6/6, also in CI |

## Running it
```bash
tools/build.sh                 # STM32CubeIDE toolchain (or: make -C firmware)
tools/flash.sh                 # ST-LINK on the Nucleo
python3 -m venv --system-site-packages host/.venv && host/.venv/bin/pip install -r requirements.txt
host/.venv/bin/python host/viewer.py --scenario block
```
In the monitor, switch the **Scheduler**, raise the **Analysis load**, press **Download ECG episode** or **Inject bug**, and change the patient's rhythm or the pacing mode.

Only the Nucleo board is needed: USART2 over the ST-LINK USB at 921600 baud, LED on PA5, button on PC13.

## Limits
- The heart is a timing model, not physiology. ECG shapes are drawn for display only.
- USB adds about 1 ms of jitter to when beats arrive; the board's measurements are unaffected.
- The board runs on its internal oscillator, so its second is about 7 ppm off the laptop's.

## Layout
| Path | What |
|---|---|
| `firmware/pacemaker/Src/pacer.c` | VVI / DDD / VOO timing logic |
| `firmware/pacemaker/Src/app.c` | tasks, super-loop mode, task watchdog, commands |
| `firmware/pacemaker/Src/safety.c` | hardware watchdog, CPU report, fault reports |
| `firmware/pacemaker/Src/link.c` | USART link, 1 µs timestamps |
| `firmware/pacemaker/Src/trace.c` | context-switch and loop-step trace for the monitor |
| `firmware/tests/` | unit tests for `pacer.c` on the PC |
| `host/heart.py` | simulated heart |
| `host/viewer.py` | live monitor |

## Credits and licence
Started from ST's `FreeRTOS_Queues` example for the NUCLEO-G474RE ([STM32CubeG4](https://github.com/STMicroelectronics/STM32CubeG4), BSD-3-Clause): project files, clock setup and HAL timebase. FreeRTOS kernel V10.3.1 (MIT), ST HAL and CMSIS (BSD-3-Clause / Apache-2.0) are included with their own licences. The pacemaker logic, tasks, safety code, heart simulator and monitor were written for this project and are [MIT](LICENSE).
