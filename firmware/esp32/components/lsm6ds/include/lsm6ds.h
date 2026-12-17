#pragma once

#include <stdint.h>
#include <stdbool.h>
#include "esp_err.h"
#include "driver/spi_master.h"
#include "driver/gpio.h"

#ifdef __cplusplus
extern "C" {
#endif

typedef enum {
    LSM6DS_MODEL_DSO = 0,   /* WHO_AM_I = 0x6C */
    LSM6DS_MODEL_DS3,       /* WHO_AM_I = 0x69 */
    LSM6DS_MODEL_DSV,       /* WHO_AM_I = 0x70 */
} lsm6ds_model_t;

typedef struct {
    spi_host_device_t spi_host;
    int mosi_gpio;
    int miso_gpio;
    int sclk_gpio;
    int cs_gpio;
    int int1_gpio;          /* -1 to disable DRDY interrupt */
    int spi_clock_hz;       /* Up to 10 MHz */
    lsm6ds_model_t model;
    uint16_t odr_hz;        /* 104, 208, 416, 833, 1666, 3332, 6664 */
    uint8_t accel_fs_g;     /* 2, 4, 8, 16 */
    uint16_t gyro_fs_dps;   /* 250, 500, 1000, 2000 */
} lsm6ds_config_t;

typedef struct {
    int16_t gyro[3];        /* X, Y, Z raw 16-bit */
    int16_t accel[3];       /* X, Y, Z raw 16-bit */
} lsm6ds_raw_data_t;

typedef struct lsm6ds_dev_s *lsm6ds_handle_t;

typedef void (*lsm6ds_drdy_cb_t)(void *arg);

esp_err_t lsm6ds_init(const lsm6ds_config_t *cfg, lsm6ds_handle_t *out_handle);
esp_err_t lsm6ds_deinit(lsm6ds_handle_t handle);

esp_err_t lsm6ds_register_drdy_isr(lsm6ds_handle_t handle, lsm6ds_drdy_cb_t cb, void *arg);
esp_err_t lsm6ds_read_raw_6axis(lsm6ds_handle_t handle, lsm6ds_raw_data_t *out);
esp_err_t lsm6ds_read_who_am_i(lsm6ds_handle_t handle, uint8_t *who_am_i);

/* Die temperature in °C. One 2-byte burst read of OUT_TEMP_L/H (0x20/0x21);
 * the sensor's temperature output rate is fixed (~12.5 Hz) and independent of
 * the accelerometer ODR, so reading it once per second is plenty.
 * Conversion uses the datasheet sensitivity (LSM6DSO/DSV: 256 LSB/°C,
 * LSM6DS3: 16 LSB/°C; 25 °C reads 0). Verify against a known room
 * temperature once — if the value is off by a large factor, the sensitivity
 * for your part is different. */
esp_err_t lsm6ds_read_temp_c(lsm6ds_handle_t handle, float *out_c);

/* LSM6DSO tagged FIFO. Returns the number of gyro+accel pairs, or a negative esp_err_t. */
bool lsm6ds_fifo_is_enabled(lsm6ds_handle_t handle);
int lsm6ds_fifo_read(lsm6ds_handle_t handle, lsm6ds_raw_data_t *out, int max_out);

/* Number of times the sensor reported FIFO_OVR (FIFO full → samples lost).
 * This is the only reliable drop counter: the ringbuffer drop counter in the
 * pipeline only sees packets that never made it into the buffer. */
uint32_t lsm6ds_fifo_overruns(lsm6ds_handle_t handle);

/* Highest FIFO level (in words) observed so far. The LSM6DSO FIFO holds 512
 * words; if this approaches that, the read loop is not keeping up. */
int lsm6ds_fifo_level_max(lsm6ds_handle_t handle);

/* Diagnostics: how many FIFO words carried each tag. Pairing only accepts
 * GYRO (0x01) and XL (0x02); any other tag is silently skipped, so a mismatch
 * between tag_count(1) and tag_count(2) points straight at dropped samples. */
uint32_t lsm6ds_fifo_tag_count(lsm6ds_handle_t handle, int tag);
uint32_t lsm6ds_fifo_words_read(lsm6ds_handle_t handle);

/* Words whose tag was neither GYRO nor XL (dropped by the pairing loop), and
 * how many times the read loop bailed out after two consecutive all-invalid
 * rounds. A rising stuck count means the sensor stopped answering — the
 * caller is expected to re-initialise the sensor. */
uint32_t lsm6ds_fifo_invalid_tags(lsm6ds_handle_t handle);
uint32_t lsm6ds_fifo_stuck_events(lsm6ds_handle_t handle);

/* WHO_AM_I as read at init, cached. Does not touch SPI, so it is safe to call
 * from any task while the acquisition loop is polling the bus. Use this for
 * status output; lsm6ds_read_who_am_i() is for probing a sensor that is not
 * being acquired. */
uint8_t lsm6ds_who_am_i_cached(lsm6ds_handle_t handle);

float lsm6ds_accel_lsb_to_g(lsm6ds_handle_t handle);
float lsm6ds_gyro_lsb_to_dps(lsm6ds_handle_t handle);

/* Runtime reconfiguration: rewrite ODR / full-scale registers in place, without
 * re-initialising the SPI bus or rebooting. The FIFO is flushed so no sample
 * taken with the old range reaches the host. Invalid values are rejected. */
esp_err_t lsm6ds_apply_config(lsm6ds_handle_t handle, uint16_t odr_hz,
                              uint8_t accel_fs_g, uint16_t gyro_fs_dps);

/* Read back what is currently configured. Any pointer may be NULL. */
void lsm6ds_get_config(lsm6ds_handle_t handle, uint16_t *odr_hz,
                       uint8_t *accel_fs_g, uint16_t *gyro_fs_dps);

#ifdef __cplusplus
}
#endif
