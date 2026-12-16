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

- **A status at the top**, with the reason in one sentence: **Operational** (every check passes), **Degraded** (still pacing, but late or wasteful), **Not operational** (the heart went unprotected, e.g. "the heart went 2.4 s without a beat") or **Off**.
- **Status card**: the same status, above six checks (no pauses, pulses on time, beats noticed quickly, no pulse at a dangerous moment, no wasted pulses, no freeze or reboot), each with the measured value.
- **The patient's heart**: a block diagram of how a beat travels (natural pacemaker, top chambers, relay, pumping chambers) and where the pacemaker joins in. Each block lights up as it fires: green when the heart started the beat, blue when a pulse did. In heart block the relay is marked as blocked. Beside it: the ECG and what this patient needs.
- **Timing lanes under the ECG**, like the marker channel on a real pacemaker programmer: the moments a pulse would be dangerous, and the pacemaker's countdown. The countdown restarts when the heart beats and sends a pulse when it runs out. Its position comes from the board's own timestamps, and it continues past "now" to show when the next pulse is due.
- **Inside the board**: a live diagram of how a heartbeat travels through the STM32, and what the CPU did, from the board's own trace.
- **Response times**: how long each step took for the last beat and the last pulse, on a log scale with the 1 ms limit, and how late every pulse was over the last minute.

Under FreeRTOS, the diagram shows the interrupt waking the pacing task, which interrupts whatever lower-priority job is running:

![Monitor under FreeRTOS: all checks green while a download runs; the close-up shows the pacing task interrupting the download for 42 µs](media/monitor_rtos.png)

In super-loop mode it becomes a ring of steps. The board marks which step the loop is in, so you can watch it sit in the 3 s download while a beat waits in the inbox and the pulse goes overdue:

![Monitor in super-loop mode: stuck in the ECG download, pulse overdue, heart paused for 2.4 s, verdict red](media/monitor_loop.png)

### Inside FreeRTOS: task states, priorities, interrupts and the queue
Besides context switches, the board traces FreeRTOS's own hooks (`traceMOVED_TASK_TO_READY_STATE`, `traceTASK_DELAY_UNTIL`, `traceTASK_NOTIFY_TAKE_BLOCK`, `traceBLOCKING_ON_QUEUE_RECEIVE`, `traceTASK_NOTIFY_GIVE_FROM_ISR`, `traceQUEUE_SEND_FROM_ISR`, ...): when a task becomes ready, what it blocks on, which interrupt woke it, and how full the command queue is. The monitor replays these into each task's state.

![Task states: solid = running, amber = ready, thin = waiting. In the close-up, Analysis and ECG download turn amber while the pacing task holds the CPU for 43 µs](media/rtos_states.png)

Amber means **ready**: the task wants the CPU but a higher-priority task has it. In the close-up, the two priority-1 tasks (analysis and download) time-slice with each other and both turn amber the moment the pacing task (priority 6) is woken. The **Priorities & queues** view shows the same live data as a diagram:

![Priority view: FreeRTOS (top) wakes the pacing task straight from the timer and serial interrupts; super-loop (bottom) runs one task while the others are paused, and interrupts only set flags](media/rtos_priorities.png)

- **Top, FreeRTOS:** tasks stacked by priority, each with its state and what it is waiting for ("waiting for a beat or the timer", "sleeping until its next turn", "waiting for a command"). The timer and serial interrupts wake the pacing task by direct-to-task notification, and the arrow lights up each time. Serial command lines go through a 4-slot queue to the command task.
- **Bottom, super-loop:** one task at the top priority does everything. The other tasks are paused, and the command task is starved, left ready but never run. Interrupts still fire, but they only set flags that the loop reads when it gets round to them.

The board also reports each task's priority and state once a second, so tasks that have been asleep a long time start out with the right state. The extra trace hooks cost about 2–3 µs at the worst pace: on fw 0.9.0, the VVI and safety checks are 5/5 with pace error 12–14 µs, and a 30 s run at 80 % load with downloads has 0 serial drops.

### Side by side: FreeRTOS vs super-loop
The monitor can run the same test twice on the board, once under FreeRTOS and once as a super-loop, and replay both recordings in sync (`viewer.py --compare out.gif --test upload|freeze|sensing`). The pacing code, patient and load are identical; only the software structure differs. All three were recorded on the NUCLEO-G474RE with the simulated heart.

| Test | FreeRTOS | Super-loop |
|---|---|---|
| Heart block, 80 % load, 3 s download | every pulse on time, worst 10 µs late | heart went 2.4 s without a beat; worst pulse 69 ms late |
| Heart block, 50 % load, analysis code freezes | pacing never stopped, worst 10 µs late; only the frozen task was restarted (1.0 s) | whole board froze; watchdog reboot after 4.2 s; heart went 2.4 s without a beat |
| Healthy heart, 80 % load, 3 s download | all 12 beats noticed, each within 11 µs | missed 2 of 12 beats; one noticed 516 ms late |

**1. A long job (the doctor's ECG download)**

![Download test side by side](media/compare_download.gif)

The super-loop runs one step at a time, so while the 3 s download runs, nothing else does, including the check for whether a pulse is due. The patient got no pulse and survived only on the heart's own 25/min backup rhythm. Under FreeRTOS the pacing task has the highest priority: the scheduler switches to it the moment its deadline arrives, in the middle of the download. The download takes longer (about 6 s instead of 3, because it shares the CPU with the analysis task), but no pulse waits for it.

*Inference:* under a super-loop, the worst-case pacing delay equals the longest job anywhere in the loop, so adding any feature can break pacing. With preemptive priorities, pacing timing depends only on pacing code and interrupts.

**2. A software bug (the analysis code gets stuck forever)**

![Freeze test side by side](media/compare_freeze.gif)

Under FreeRTOS only the analysis task is stuck. A monitor task sees that it stopped checking in and restarts just that task about 1 s later, while pacing carries on. In the super-loop, the stuck step is the whole program, so the only fix is the hardware watchdog rebooting the chip: about 4 s of hang plus restart, with no pulses.

*Inference:* tasks isolate faults. A bug in a non-critical feature costs that feature, not the life-critical function. A super-loop can only recover by restarting everything.

**3. A healthy heart during the download (sensing)**

![Sensing test side by side](media/compare_sensing.gif)

Pacing well also means hearing the heart, so as not to pulse on top of its own beats. Under FreeRTOS each beat's interrupt wakes the pacing task within about 11 µs, even mid-download. In the super-loop the interrupt can only leave a "beat pending" flag for the loop to pick up later. Several beats during one long step collapse into one flag, so beats are lost and the one that is seen is hundreds of ms stale. This heart was fine on its own, so no harm came of it. For an intermittent patient, the pacemaker's view of the heart would be wrong for 3 s.

*Inference:* a slow loop does not just delay outputs, it loses inputs. Event-driven tasks with an interrupt per event keep every event and its exact time.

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
| `host/visuals.py` | heart block diagram, response times, side-by-side replay |
| `host/theme.py` | colours, fonts and number format shared by the monitor views |
| `host/viewer.py` | live monitor |

## Credits and licence
Started from ST's `FreeRTOS_Queues` example for the NUCLEO-G474RE ([STM32CubeG4](https://github.com/STMicroelectronics/STM32CubeG4), BSD-3-Clause): project files, clock setup and HAL timebase. FreeRTOS kernel V10.3.1 (MIT), ST HAL and CMSIS (BSD-3-Clause / Apache-2.0) are included with their own licences. The pacemaker logic, tasks, safety code, heart simulator and monitor were written for this project and are [MIT](LICENSE).
