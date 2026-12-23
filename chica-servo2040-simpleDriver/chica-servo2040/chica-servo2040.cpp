/**
 * Copyright (c) 2023 Eddie Carrera
 * MIT License
 */

#include "main.h"
using namespace plasma;
using namespace servo;

/////////////* Global Variables */////////////
/* Create an array of servo pointers */
const int START_PIN = servo2040::SERVO_1;
const int END_PIN = servo2040::SERVO_18;
const int NUM_SERVOS = (END_PIN - START_PIN) + 1;
ServoCluster servos = ServoCluster(pio0, 0, START_PIN, NUM_SERVOS);

/* Set up the shared analog inputs */
Analog sen_adc = Analog(servo2040::SHARED_ADC);
Analog vol_adc = Analog(servo2040::SHARED_ADC, servo2040::VOLTAGE_GAIN);
Analog cur_adc = Analog(servo2040::SHARED_ADC, servo2040::CURRENT_GAIN,
						servo2040::SHUNT_RESISTOR, servo2040::CURRENT_OFFSET);

/* Set up the analog multiplexer, including the pin for controlling pull-up/pull-down */
AnalogMux mux = AnalogMux(servo2040::ADC_ADDR_0, servo2040::ADC_ADDR_1, servo2040::ADC_ADDR_2,
						  PIN_UNUSED, servo2040::SHARED_ADC);

/* Create the LED bar, using PIO 1 and State Machine 0 */
WS2812 led_bar(servo2040::NUM_LEDS, pio1, 0, servo2040::LED_DATA);

static bool servoEnabled = false;
static bool selfTestMode = false;

static constexpr int SWEEP_MIN_US = 1000;
static constexpr int SWEEP_MAX_US = 2000;
static constexpr int SWEEP_CENTER_US = (SWEEP_MIN_US + SWEEP_MAX_US) / 2;
static constexpr int SWEEP_STEP_DEGREES = 5;
static constexpr uint SWEEP_STEP_MS = 30;
static constexpr uint SWEEP_WAYPOINT_HOLD_MS = 300;

struct SelfTestSweep {
	absolute_time_t next_step;
	int channel = START_PIN;
	int angle = 90;
	int direction = -1;
};

static SelfTestSweep sweep{};

static void set_servo_enabled(bool enabled)
{
	gpio_put(A0_GPIO_PIN, enabled);
	servoEnabled = enabled;
	if (enabled)
		servos.enable_all();
	else
		servos.disable_all();
}

static void set_self_test_mode(bool enabled)
{
	if (enabled == selfTestMode)
		return;

	selfTestMode = enabled;
	set_servo_enabled(false);
	if (enabled)
		sweep = {make_timeout_time_ms(500)};
}

static void update_self_test_sweep()
{
	if (!selfTestMode || !time_reached(sweep.next_step))
		return;

	if (!servoEnabled)
	{
		for (int pin = START_PIN; pin <= END_PIN; ++pin)
			servos.pulse(pin, SWEEP_CENTER_US, false);
		set_servo_enabled(true);
		sweep.next_step = make_timeout_time_ms(1500);
		return;
	}

	sweep.angle += sweep.direction * SWEEP_STEP_DEGREES;
	const int pulse_us = SWEEP_MIN_US + (sweep.angle * (SWEEP_MAX_US - SWEEP_MIN_US) + 90) / 180;
	servos.pulse(sweep.channel, pulse_us);

	uint delay_ms = SWEEP_STEP_MS;
	if (sweep.angle == 0 || sweep.angle == 180)
	{
		sweep.direction = -sweep.direction;
		delay_ms += SWEEP_WAYPOINT_HOLD_MS;
	}
	else if (sweep.angle == 90 && sweep.direction < 0)
	{
		sweep.channel = sweep.channel == END_PIN ? START_PIN : sweep.channel + 1;
		delay_ms += SWEEP_WAYPOINT_HOLD_MS;
	}
	sweep.next_step = make_timeout_time_ms(delay_ms);
}

int main()
{
	/*******************************************************************************
	 * Initializations
	 ******************************************************************************/
	/* Initialize the servo cluster */
	servos.init();

	/* Initialize analog inputs with pull downs */
	for (auto i = 0u; i < servo2040::NUM_SENSORS; i++)
	{
		mux.configure_pulls(servo2040::SENSOR_1_ADDR + i, false, true);
	}

	/* Initialize A0,A1,A2 */
	gpio_init_mask(A0_GPIO_MASK | A1_GPIO_MASK | A3_GPIO_MASK);
	gpio_set_dir_masked(A0_GPIO_MASK | A1_GPIO_MASK | A3_GPIO_MASK,
						GPIO_OUTPUT_MASK); // Set output
	gpio_put_masked(A0_GPIO_MASK | A1_GPIO_MASK | A3_GPIO_MASK,
					GPIO_LOW_MASK); // Set LOW

	stdio_init_all();
	led_bar.start();
	bool waiting_for_usb = true;

	/*******************************************************************************
	 * Application
	 ******************************************************************************/
	while (1)
	{
		parse_and_command_task();
		update_self_test_sweep();

		if (waiting_for_usb)
		{
			if (stdio_usb_connected())
			{
				led_bar.clear();
				waiting_for_usb = false;
			}
			else
				pendingVCP_ledSequence();
		}
	}
}

/*******************************************************************************
 * Function Definitions
 ******************************************************************************/
/*******************************************************************************
 * Core Functions
 ******************************************************************************/
void parse_and_command_task(void)
{
	cmdPkt curr_cmdPkt;
	int input;

	input = getchar_timeout_us(GETC_TIMEOUT_US);

	while (input != PICO_ERROR_TIMEOUT)
	{
		/***************************** START OF PARSING *************************************/
		// Check if command
		if (input == SET_CMD || input == GET_CMD)
		{
			const int start = getchar_timeout_us(GETC_TIMEOUT_US);
			const int count = getchar_timeout_us(GETC_TIMEOUT_US);
			if (start < 0 || count <= 0 || start + count > cmdPin_num)
				return;
			if (start < SELF_TEST_MODE && start + count > SELF_TEST_MODE)
				return;
			curr_cmdPkt.startIdx = start;
			curr_cmdPkt.count = count;
			curr_cmdPkt.cmd = input == SET_CMD ? set : get;

			if (curr_cmdPkt.cmd == set)
			{
				for (uint idx = 0; idx < curr_cmdPkt.count; idx++)
				{
					const int low = getchar_timeout_us(GETC_TIMEOUT_US);
					const int high = getchar_timeout_us(GETC_TIMEOUT_US);
					if (low < 0 || low > 0x7f || high < 0 || high > 0x7f)
						return;
					curr_cmdPkt.valueBuff[idx] = low | (high << 7);
				}
			}
			/***************************** END OF PARSING *************************************/

			/* NOTE:
				The self-test register selects the autonomous sweep. Servo writes
				and relay writes switch back to manual control.

			*/
			/***************************** RUN COMMAND *************************************/
			if (curr_cmdPkt.cmd == set)
			{
				if (start == SELF_TEST_MODE)
				{
					if (curr_cmdPkt.valueBuff[0] <= 1)
						set_self_test_mode(curr_cmdPkt.valueBuff[0] == 1);
					return;
				}
				if (start <= SERVO18 || (start <= RELAY && start + count > RELAY))
					set_self_test_mode(false);

				for (uint idx = 0; idx < curr_cmdPkt.count; idx++, curr_cmdPkt.startIdx++)
				{
					// startIdx is servo
					if (curr_cmdPkt.startIdx <= SERVO18)
					{
						servos.pulse(cmdPin_to_hardwarePin((cmdPins)curr_cmdPkt.startIdx),
									 						curr_cmdPkt.valueBuff[idx], servoEnabled);
					}
					// startIdx is A0/A1/A2
					else if (curr_cmdPkt.startIdx >= RELAY)
					{
						bool enableState = curr_cmdPkt.valueBuff[idx] ? true : false;

						if (curr_cmdPkt.startIdx == RELAY)
							set_servo_enabled(enableState);
						else
							gpio_put(cmdPin_to_hardwarePin((cmdPins)curr_cmdPkt.startIdx), enableState);
					}

				} // for (auto idx = 0; idx < currCmd.count; idx++, currCmd.startIdx++)
			}	  // if (currCmd.cmd == set)
			else if (curr_cmdPkt.cmd == get)
			{
				uint tx[3] = {GET_CMD, curr_cmdPkt.startIdx, curr_cmdPkt.count};
				vcp_transmit(tx, 3);

				for (uint idx = 0; idx < curr_cmdPkt.count; idx++, curr_cmdPkt.startIdx++)
				{
					// startIdx is servo
					if (curr_cmdPkt.startIdx <= SERVO18)
					{
						uint pwmValue = 0;
						uint mappedPin = cmdPin_to_hardwarePin((cmdPins)curr_cmdPkt.startIdx);
						pwmValue = servos.pulse(mappedPin);
						tx[0] = pwmValue & 0x7F;
						tx[1] = (pwmValue >> 7) & 0x7F;
						vcp_transmit(tx, 2);
					}
					// startIdx is touch sensor
					else if (curr_cmdPkt.startIdx <= TS6)
					{
						uint mappedPin = cmdPin_to_hardwarePin((cmdPins)curr_cmdPkt.startIdx);
						float sensor_voltage = read_analogPin(mappedPin);
						uint voltage_binary = round(sensor_voltage * b1024_3_3V_RATIO);// only send request pin voltage
						tx[0] = voltage_binary & 0x7F;
						tx[1] = (voltage_binary >> 7) & 0x7F;
						vcp_transmit(tx, 2);
					}
					else if (curr_cmdPkt.startIdx == CURR)
					{
						float current_f = read_current();
						uint current_binary = round(current_f / CURR_LSb) + 512;
						tx[0] = current_binary & 0x7F;
						tx[1] = (current_binary >> 7) & 0x7F;
						vcp_transmit(tx, 2);
					}
					else if (curr_cmdPkt.startIdx == VOLT)
					{
						float voltage_f = read_voltage();
						uint voltage_binary = round(voltage_f * b1024_3_3V_RATIO);
						tx[0] = voltage_binary & 0x7F;
						tx[1] = (voltage_binary >> 7) & 0x7F;
						vcp_transmit(tx, 2);
					}
					else if (curr_cmdPkt.startIdx == SELF_TEST_MODE)
					{
						tx[0] = selfTestMode;
						tx[1] = 0;
						vcp_transmit(tx, 2);
					}

				} // for (auto idx = 0; idx < currCmd.count; idx++, currCmd.startIdx++)
			}	  // else if (currCmd.cmd == get)

			/***************************** COMMAND END *************************************/
			return;

		}

		/***************************** CHECK IF MORE DATA *************************************/

		input = getchar_timeout_us(GETC_TIMEOUT_US);
	} // while (input != PICO_ERROR_TIMEOUT)
}
/*******************************************************************************
 ******************************************************************************/

/*******************************************************************************
 * VCP/Parsing Support Functions
 ******************************************************************************/
uint cmdPin_to_hardwarePin(cmdPins cmdPin)
{
	return RP_hardwarePins_table[cmdPin];
}
/*******************************************************************************
 ******************************************************************************/
void vcp_transmit(uint *txbuff, uint size)
{
	for (uint byte = 0; byte < size; byte++)
	{
		putchar_raw(txbuff[byte]);
	}
}

/*******************************************************************************
 * LED Support Functions
 ******************************************************************************/
void pendingVCP_ledSequence(void)
{
	static absolute_time_t next_update = get_absolute_time();
	static float offset = 0.0;
	const uint updates = 50;
	if (!time_reached(next_update))
		return;
	next_update = make_timeout_time_ms(1000 / updates);

	offset += 0.005;

	// Update all the LEDs
	for (auto i = 0u; i < servo2040::NUM_LEDS; i++)
	{
		float hue = (float)i / (float)servo2040::NUM_LEDS;
		led_bar.set_hsv(i, hue + offset, 1.0f, BRIGHTNESS);
	}
}

/*******************************************************************************
 * Sensing Support Functions
 ******************************************************************************/
float read_current(void)
{
	mux.select(servo2040::CURRENT_SENSE_ADDR);
	return (cur_adc.read_current());
}
/*******************************************************************************
 ******************************************************************************/
float read_voltage(void)
{
	mux.select(servo2040::VOLTAGE_SENSE_ADDR);
	return (vol_adc.read_voltage());
}
/*******************************************************************************
 ******************************************************************************/
float read_analogPin(uint sensorAddress)
{
	mux.select(sensorAddress);
	return (sen_adc.read_voltage());
}
