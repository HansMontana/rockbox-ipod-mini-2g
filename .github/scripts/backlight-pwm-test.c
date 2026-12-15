/* Focused host test for the PWM state machine in firmware/backlight.c. */
#include "config.h"
#include "timer.h"

#undef CONFIG_BACKLIGHT_FADING
#define CONFIG_BACKLIGHT_FADING BACKLIGHT_FADING_PWM
#ifndef BACKLIGHT_BRIGHTNESS_PWM
#define BACKLIGHT_BRIGHTNESS_PWM
#endif

/* Model the target's ISR and normal GPIO operations with observable stubs. */
bool backlight_hw_init(void);
void backlight_hw_on(void);
void backlight_hw_off(void);
void backlight_hw_brightness(int value);

#define _backlight_on_isr() backlight_hw_on()
#define _backlight_off_isr() backlight_hw_off()
#define _backlight_on_normal() backlight_hw_on()
#define _backlight_off_normal() backlight_hw_off()

#include "../../firmware/backlight.c"

#include <stdio.h>

static bool gpio_on;
static unsigned int timer_register_calls;
static unsigned int timer_unregister_calls;
static unsigned int timer_period_calls;
static long last_timer_period;
static unsigned int failed_registrations;
static void (*registered_timer_callback)(void);

bool backlight_hw_init(void)
{
    return true;
}

void backlight_hw_on(void)
{
    gpio_on = true;
}

void backlight_hw_off(void)
{
    gpio_on = false;
}

void backlight_hw_brightness(int value)
{
    (void)value;
}

bool timer_register(int reg_prio, void (*unregister_callback)(void),
                    long cycles, void (*timer_callback)(void)
                    IF_COP(, int core))
{
    (void)reg_prio;
    (void)unregister_callback;
    (void)cycles;
    IF_COP((void)core;)

    timer_register_calls++;
    if (failed_registrations > 0)
    {
        failed_registrations--;
        return false;
    }

    registered_timer_callback = timer_callback;
    return true;
}

bool timer_set_period(long cycles)
{
    timer_period_calls++;
    last_timer_period = cycles;
    return true;
}

void timer_unregister(void)
{
    timer_unregister_calls++;
    registered_timer_callback = NULL;
}

static int fail(const char *message, int line)
{
    fprintf(stderr, "backlight PWM test failed at line %d: %s\n",
            line, message);
    return 1;
}

#define CHECK(condition) \
    do { if (!(condition)) return fail(#condition, __LINE__); } while (0)

static void reset_state(void)
{
    bl_dim_target = 0;
    bl_dim_current = 0;
    bl_dim_fraction = 0;
    bl_dim_step = 0;
    bl_dim_state = DIM_STATE_START;
    bl_dim_timer_failed = false;
    bl_timer_active = false;
    bl_fade_in_step = 0;
    bl_fade_out_step = 0;
    gpio_on = false;
    timer_register_calls = 0;
    timer_unregister_calls = 0;
    timer_period_calls = 0;
    last_timer_period = 0;
    failed_registrations = 0;
    registered_timer_callback = NULL;
}

int main(void)
{
    const int partial = 120;
    unsigned int previous_register_calls;
    unsigned int previous_unregister_calls;

    reset_state();
    failed_registrations = 1;

    /* First registration fails: preserve the fallback and retry marker. */
    backlight_dim(partial);
    CHECK(timer_register_calls == 1);
    CHECK(!bl_timer_active);
    CHECK(bl_dim_timer_failed);
    CHECK(bl_dim_current == partial);
    CHECK(gpio_on);

    /* The failed partial target is retried and starts the PWM timer. */
    backlight_retry_failed_dim();
    CHECK(timer_register_calls == 2);
    CHECK(bl_timer_active);
    CHECK(!bl_dim_timer_failed);
    CHECK(registered_timer_callback == backlight_isr);
    CHECK(bl_dim_current == partial);
    CHECK(bl_dim_fraction == (partial << 16));

    /* Intermediate PWM cycles continue running rather than idling. */
    registered_timer_callback();
    CHECK(bl_timer_active);
    CHECK(gpio_on);
    CHECK(bl_dim_state == DIM_STATE_MAIN);
    CHECK(timer_period_calls == 1);
    CHECK(last_timer_period ==
          ((TIMER_FREQ * BL_PWM_INTERVAL / 1000) * partial >> BL_PWM_BITS));

    registered_timer_callback();
    CHECK(bl_timer_active);
    CHECK(!gpio_on);
    CHECK(bl_dim_state == DIM_STATE_START);
    CHECK(timer_unregister_calls == 0);
    CHECK(timer_period_calls == 2);
    CHECK(last_timer_period ==
          ((TIMER_FREQ * BL_PWM_INTERVAL / 1000) *
           (BL_PWM_COUNT - partial) >> BL_PWM_BITS));

    /* Repeated steady-target requests must not churn timer ownership. */
    previous_register_calls = timer_register_calls;
    previous_unregister_calls = timer_unregister_calls;
    backlight_dim(partial);
    CHECK(timer_register_calls == previous_register_calls);
    CHECK(timer_unregister_calls == previous_unregister_calls);
    CHECK(bl_timer_active);

    /* A new partial target restarts the running timer at the new duty. */
    backlight_dim(160);
    CHECK(timer_register_calls == previous_register_calls + 1);
    CHECK(timer_unregister_calls == previous_unregister_calls + 1);
    CHECK(bl_timer_active);
    CHECK(bl_dim_current == 160);
    CHECK(bl_dim_fraction == (160 << 16));

    /* Endpoint targets use direct GPIO and release the PWM timer. */
    backlight_dim(0);
    CHECK(!bl_timer_active);
    CHECK(!bl_dim_timer_failed);
    CHECK(!gpio_on);
    CHECK(timer_unregister_calls == previous_unregister_calls + 2);

    previous_register_calls = timer_register_calls;
    backlight_dim(BL_PWM_COUNT);
    CHECK(gpio_on);
    CHECK(!bl_timer_active);
    CHECK(timer_register_calls == previous_register_calls);

    puts("backlight PWM state-machine checks passed");
    return 0;
}
