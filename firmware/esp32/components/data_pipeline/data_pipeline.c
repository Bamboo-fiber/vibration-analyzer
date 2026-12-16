#include "data_pipeline.h"

#include <string.h>
#include "freertos/task.h"
#include "esp_timer.h"
#include "esp_log.h"
#include "esp_check.h"
#include "esp_system.h"

static const char *TAG = "data_pipeline";

/* 两颗传感器同跑时 USB 流量翻倍（6664 Hz 下 12 B × 6664 × 2 ≈ 160 KB/s），
 * 缓冲上限给到 256 KB；实际大小按开机时的可用堆动态定（见 data_pipeline_init），
 * 因为这块板子开机只有 ~265 KB 堆，写死 256 KB 会直接 ESP_ERR_NO_MEM。 */
#define RB_USB_SIZE      (256 * 1024)
#define RB_USB_MIN       (64 * 1024)
#define RB_WIFI_SIZE     (32 * 512)    /* 512 frames */
#define RB_STORAGE_SIZE  (32 * 1024)   /* 1024 frames = 32 KB buffer for Flash writes */
#define FIFO_BATCH       128
#define USB_PKT_MAX      2048
#define USB_MAX_SAMPLES  ((USB_PKT_MAX - IMU_USB_HDR_SIZE) / IMU_USB_SAMPLE_BYTES)
#define USB_BATCH_US     20000
/* 温度输出率固定 ~12.5 Hz，与加速度 ODR 无关；1 s 读一次足够，且不会给
 * 已经吃紧的 FIFO 轮询再加事务。 */
#define TEMP_PERIOD_US   1000000

static volatile uint16_t s_odr_hz = 416;
static bool s_use_drdy = true;
static TaskHandle_t s_acq_task = NULL;
/* Set while the sensors are being reconfigured; the acquisition task parks
 * until it clears, so it never reads a sample that straddles two configs. */
static volatile bool s_reconfig = false;

static RingbufHandle_t s_rb_usb = NULL;
static RingbufHandle_t s_rb_wifi = NULL;
static RingbufHandle_t s_rb_storage = NULL;

static volatile bool s_usb_en = false;
static volatile bool s_wifi_en = false;
static volatile bool s_storage_en = false;

static uint16_t s_seq = 0;            /* 32 字节本地帧的序号（Wi-Fi / Flash） */
static volatile uint32_t s_wifi_drops = 0;
static volatile uint32_t s_storage_drops = 0;

/* 每颗传感器一份上下文：SPI 句柄、FIFO 批次、自己的时间轴、自己的批量包。 */
typedef struct {
    lsm6ds_handle_t imu;
    bool present;
    bool use_fifo;
    lsm6ds_raw_data_t fifo_batch[FIFO_BATCH];
    /* Running sample clock for the FIFO path. Each sample advances it by one
     * period, so consecutive samples are always exactly period_us apart and the
     * host's gap-based drop detector sees a continuous stream. The old code
     * recomputed every timestamp from esp_timer_get_time() per batch, so polling
     * jitter (measured ~21.9 ms per batch vs 19.8 ms of samples) showed up as
     * fake dropped frames on the host. Real losses are reported separately via
     * lsm6ds_fifo_overruns(). */
    uint64_t fifo_ts;
    bool fifo_ts_valid;
    /* 传感器自恢复：FIFO 读死循环被新防护拦住后，靠这些计数决定重置还是重启。 */
    uint32_t last_stuck;
    uint32_t sensor_resets;
    uint32_t reset_fail;
    uint8_t usb_pkt[USB_PKT_MAX];
    uint16_t usb_count;
    uint64_t usb_t0;
    uint32_t usb_period;
    int64_t usb_arm_us;
    volatile uint32_t total_samples;
    volatile uint32_t usb_drops;
    volatile float temp_c;
    volatile bool temp_valid;
    int64_t last_temp_us;
} sensor_ctx_t;

static sensor_ctx_t s_ctx[DATA_PIPELINE_MAX_SENSORS];
static int s_n_sensors = 0;

static void IRAM_ATTR drdy_isr_cb(void *arg)
{
    BaseType_t hp_woken = pdFALSE;
    if (s_acq_task) {
        vTaskNotifyGiveFromISR(s_acq_task, &hp_woken);
        if (hp_woken == pdTRUE) {
            portYIELD_FROM_ISR();
        }
    }
}

static void usb_flush(sensor_ctx_t *c, int idx)
{
    if (c->usb_count == 0 || !s_rb_usb) {
        c->usb_count = 0;
        return;
    }

    imu_usb_hdr_t hdr = {
        .magic = { (idx == 0) ? IMU_USB_MAGIC_0 : IMU_USB_MAGIC2_0,
                   (idx == 0) ? IMU_USB_MAGIC_1 : IMU_USB_MAGIC2_1 },
        .count = c->usb_count,
        .t0_us = c->usb_t0,
        .period_us = c->usb_period,
    };
    memcpy(c->usb_pkt, &hdr, sizeof(hdr));
    size_t len = sizeof(hdr) + (size_t)c->usb_count * IMU_USB_SAMPLE_BYTES;
    if (xRingbufferSend(s_rb_usb, c->usb_pkt, len, 0) != pdTRUE) {
        c->usb_drops += c->usb_count;
    }
    c->usb_count = 0;
}

static void usb_push(sensor_ctx_t *c, int idx, const lsm6ds_raw_data_t *raw,
                     uint64_t timestamp_us, uint32_t period_us)
{
    if (!s_usb_en || !s_rb_usb) {
        c->usb_count = 0;
        return;
    }
    if (c->usb_count == 0) {
        c->usb_t0 = timestamp_us;
        c->usb_period = period_us;
        c->usb_arm_us = esp_timer_get_time();
    }

    uint8_t *dst = c->usb_pkt + IMU_USB_HDR_SIZE
                 + (size_t)c->usb_count * IMU_USB_SAMPLE_BYTES;
    memcpy(dst, raw->gyro, sizeof(raw->gyro));
    memcpy(dst + sizeof(raw->gyro), raw->accel, sizeof(raw->accel));
    c->usb_count++;

    int64_t now = esp_timer_get_time();
    if (c->usb_count >= USB_MAX_SAMPLES || (now - c->usb_arm_us) >= USB_BATCH_US) {
        usb_flush(c, idx);
    }
}

static void publish_local_frame(int idx, const lsm6ds_raw_data_t *raw,
                                uint64_t timestamp_us, bool drdy_mode)
{
    if (!(s_wifi_en && s_rb_wifi) && !(s_storage_en && s_rb_storage)) {
        return;
    }

    imu_frame_t frame;
    memset(&frame, 0, sizeof(frame));
    frame.magic[0] = IMU_FRAME_MAGIC_0;
    frame.magic[1] = IMU_FRAME_MAGIC_1;
    frame.seq = s_seq++;
    frame.timestamp_us = timestamp_us;
    memcpy(frame.gyro, raw->gyro, sizeof(frame.gyro));
    memcpy(frame.accel, raw->accel, sizeof(frame.accel));
    frame.flags = (drdy_mode ? IMU_FLAG_DRDY_MODE : 0) |
                  (s_storage_en ? IMU_FLAG_RECORDING : 0);
    /* 32 字节帧的 reserved 原本只是填充，这里拿来放传感器编号，Wi-Fi / Flash
     * 路径也能分清是第几颗。 */
    frame.reserved = (uint32_t)idx;
    frame.crc16 = imu_crc16_ccitt((const uint8_t *)&frame, offsetof(imu_frame_t, crc16));

    if (s_wifi_en && s_rb_wifi) {
        if (xRingbufferSend(s_rb_wifi, &frame, sizeof(frame), 0) != pdTRUE) {
            s_wifi_drops++;
        }
    }
    if (s_storage_en && s_rb_storage) {
        if (xRingbufferSend(s_rb_storage, &frame, sizeof(frame), 0) != pdTRUE) {
            s_storage_drops++;
        }
    }
}

static void publish_sample(sensor_ctx_t *c, int idx, const lsm6ds_raw_data_t *raw,
                           uint64_t timestamp_us, bool drdy_mode, uint32_t period_us)
{
    c->total_samples++;
    usb_push(c, idx, raw, timestamp_us, period_us);
    publish_local_frame(idx, raw, timestamp_us, drdy_mode);
}

/* 温度由采集任务读：屏幕任务在 Core 0，跨任务访问同一个 SPI 设备会抢总线，
 * 而单颗 3332 Hz 的 FIFO 轮询已经没有余量了。 */
static void poll_temperature(sensor_ctx_t *c, int64_t now)
{
    if (now - c->last_temp_us < TEMP_PERIOD_US) {
        return;
    }
    c->last_temp_us = now;
    float t = 0.0f;
    if (lsm6ds_read_temp_c(c->imu, &t) == ESP_OK) {
        c->temp_c = t;
        c->temp_valid = true;
    }
}

/* 返回这一轮从该传感器读出了多少样本（<=0 表示这轮没有数据）。 */
static int drain_sensor(sensor_ctx_t *c, int idx, uint32_t period_us)
{
    if (!c->use_fifo) {
        lsm6ds_raw_data_t raw;
        if (lsm6ds_read_raw_6axis(c->imu, &raw) != ESP_OK) {
            return 0;
        }
        publish_sample(c, idx, &raw, (uint64_t)esp_timer_get_time(),
                       s_use_drdy, period_us);
        return 1;
    }

    int n = lsm6ds_fifo_read(c->imu, c->fifo_batch, FIFO_BATCH);

    /* 传感器停答（读数全是无效 tag）时 read 会提前返回 0。这里重置一次传感器：
     * bypass → 重写配置 → continuous。连续失败说明连寄存器都写不进去，直接重启
     * 整个芯片。 */
    uint32_t stuck = lsm6ds_fifo_stuck_events(c->imu);
    if (stuck != c->last_stuck) {
        c->last_stuck = stuck;
        c->sensor_resets++;
        ESP_LOGW(TAG, "IMU%d FIFO read stuck (%lu), re-initialising sensor",
                 idx, (unsigned long)stuck);
        uint16_t odr = 0;
        uint8_t afs = 0;
        uint16_t gfs = 0;
        lsm6ds_get_config(c->imu, &odr, &afs, &gfs);
        c->fifo_ts_valid = false;   /* re-anchor after the reset */
        c->usb_count = 0;
        if (lsm6ds_apply_config(c->imu, odr, afs, gfs) != ESP_OK) {
            if (++c->reset_fail >= 3) {
                ESP_LOGE(TAG, "IMU%d unresponsive, restarting", idx);
                esp_restart();
            }
        } else {
            c->reset_fail = 0;
        }
        return 0;
    }

    if (n <= 0) {
        if (c->usb_count > 0 &&
            (esp_timer_get_time() - c->usb_arm_us) >= USB_BATCH_US) {
            usb_flush(c, idx);
        }
        return 0;
    }

    uint64_t now = (uint64_t)esp_timer_get_time();
    if (!c->fifo_ts_valid) {
        /* Anchor the running clock to wall time once, then advance it strictly
         * by period_us per sample. */
        c->fifo_ts = now - (uint64_t)(n - 1) * period_us;
        c->fifo_ts_valid = true;
    }
    for (int i = 0; i < n; i++) {
        publish_sample(c, idx, &c->fifo_batch[i], c->fifo_ts, false, period_us);
        c->fifo_ts += period_us;
    }
    return n;
}

static void imu_acq_task(void *arg)
{
    for (int i = 0; i < s_n_sensors; i++) {
        sensor_ctx_t *c = &s_ctx[i];
        c->use_fifo = !s_use_drdy && lsm6ds_fifo_is_enabled(c->imu);
        ESP_LOGI(TAG, "IMU%d on Core %d (mode=%s)", i, xPortGetCoreID(),
                 s_use_drdy ? "DRDY_INT" : (c->use_fifo ? "FIFO_POLL" : "POLL"));
    }

    while (1) {
        /* Reconfiguration in progress: drop whatever was half-assembled and
         * wait. The new ODR / range takes effect on the next iteration. */
        if (s_reconfig) {
            for (int i = 0; i < s_n_sensors; i++) {
                s_ctx[i].usb_count = 0;
                s_ctx[i].fifo_ts_valid = false;  /* ODR may have changed */
            }
            vTaskDelay(pdMS_TO_TICKS(5));
            continue;
        }

        /* ODR can change at runtime, so both values are re-read every loop. */
        const uint16_t odr_hz = s_odr_hz ? s_odr_hz : 416;
        const uint32_t period_us = 1000000u / odr_hz;
        TickType_t poll_ticks = pdMS_TO_TICKS(1000 / odr_hz);
        if (poll_ticks == 0) {
            poll_ticks = 1;
        }

        int64_t now = esp_timer_get_time();
        int produced = 0;
        for (int i = 0; i < s_n_sensors; i++) {
            sensor_ctx_t *c = &s_ctx[i];
            if (!c->present) {
                continue;
            }
            poll_temperature(c, now);
            if (!c->use_fifo) {
                /* 直读路径：只有第 0 颗能等 DRDY 中断（ISR 只注册在它上面），
                 * 其余的按 ODR 节拍轮询。当前板子两颗都没接 INT1，走不到这里。 */
                if (s_use_drdy && i == 0) {
                    ulTaskNotifyTake(pdTRUE, pdMS_TO_TICKS(50));
                } else {
                    vTaskDelay(poll_ticks);
                }
            }
            produced += drain_sensor(c, i, period_us);
        }

        if (produced <= 0) {
            /* 两颗都空：让出 CPU。1 tick = 1 ms，这正是 3332 Hz 实测只有
             * 3153 Hz 的原因之一（每轮至少 1 ms），要提速得先改 tick 率。 */
            vTaskDelay(1);
        }
    }
}

esp_err_t data_pipeline_init(lsm6ds_handle_t *imus, int n_sensors,
                             uint16_t odr_hz, bool use_drdy_int)
{
    ESP_RETURN_ON_FALSE(imus && n_sensors >= 1 && n_sensors <= DATA_PIPELINE_MAX_SENSORS,
                        ESP_ERR_INVALID_ARG, TAG, "bad sensor list");
    ESP_RETURN_ON_FALSE(imus[0], ESP_ERR_INVALID_ARG, TAG, "imu handle is null");

    memset(s_ctx, 0, sizeof(s_ctx));
    for (int i = 0; i < n_sensors; i++) {
        if (!imus[i]) {
            continue;
        }
        s_ctx[i].imu = imus[i];
        s_ctx[i].present = true;
        s_ctx[i].last_temp_us = esp_timer_get_time();
    }
    s_n_sensors = n_sensors;
    s_odr_hz = odr_hz;
    s_use_drdy = use_drdy_int;

    /* USB 缓冲按可用堆定大小：最多吃掉一半堆（后面还要建任务、Wi-Fi 缓冲），
     * 至少留 RB_USB_MIN；一次分配失败就折半重试，绝不因为缓冲开不出来而 abort
     * ——那会让整块板子陷入重启循环，连控制台都进不去。 */
    size_t free_heap = esp_get_free_heap_size();
    size_t usb_sz = RB_USB_SIZE;
    if (usb_sz > free_heap / 2) {
        usb_sz = free_heap / 2;
    }
    if (usb_sz < RB_USB_MIN) {
        usb_sz = RB_USB_MIN;
    }
    s_rb_usb = xRingbufferCreate(usb_sz, RINGBUF_TYPE_BYTEBUF);
    while (s_rb_usb == NULL && usb_sz > RB_USB_MIN) {
        usb_sz /= 2;
        s_rb_usb = xRingbufferCreate(usb_sz, RINGBUF_TYPE_BYTEBUF);
    }
    s_rb_wifi = xRingbufferCreate(RB_WIFI_SIZE, RINGBUF_TYPE_BYTEBUF);
    s_rb_storage = xRingbufferCreate(RB_STORAGE_SIZE, RINGBUF_TYPE_BYTEBUF);

    ESP_RETURN_ON_FALSE(s_rb_usb && s_rb_wifi && s_rb_storage, ESP_ERR_NO_MEM,
                        TAG, "failed to create ringbuffers");
    ESP_LOGI(TAG, "ringbuffers: USB %u KB (free heap at init %u KB), WiFi %u B, storage %u B",
             (unsigned)(usb_sz / 1024), (unsigned)(free_heap / 1024),
             (unsigned)RB_WIFI_SIZE, (unsigned)RB_STORAGE_SIZE);
    return ESP_OK;
}

esp_err_t data_pipeline_start(void)
{
    BaseType_t ok = xTaskCreatePinnedToCore(
        imu_acq_task, "imu_acq", 4096, NULL, configMAX_PRIORITIES - 2, &s_acq_task, 1);
    ESP_RETURN_ON_FALSE(ok == pdPASS, ESP_ERR_NO_MEM, TAG, "failed to create acq task");

    if (s_use_drdy) {
        ESP_RETURN_ON_ERROR(lsm6ds_register_drdy_isr(s_ctx[0].imu, drdy_isr_cb, NULL),
                            TAG, "failed to register DRDY ISR");
    }
    return ESP_OK;
}

void data_pipeline_set_usb_stream(bool enable)      { s_usb_en = enable; }
void data_pipeline_set_wifi_stream(bool enable)     { s_wifi_en = enable; }
void data_pipeline_set_storage_record(bool enable)  { s_storage_en = enable; }

RingbufHandle_t data_pipeline_get_usb_rb(void)      { return s_rb_usb; }
RingbufHandle_t data_pipeline_get_wifi_rb(void)     { return s_rb_wifi; }
RingbufHandle_t data_pipeline_get_storage_rb(void)  { return s_rb_storage; }

int data_pipeline_sensor_count(void)
{
    return s_n_sensors;
}

bool data_pipeline_is_streaming(void)
{
    return s_usb_en || s_wifi_en || s_storage_en;
}

void data_pipeline_get_stats(int idx, data_pipeline_stats_t *out)
{
    if (!out) return;
    memset(out, 0, sizeof(*out));
    if (idx < 0 || idx >= s_n_sensors) return;

    sensor_ctx_t *c = &s_ctx[idx];
    out->present = c->present;
    if (!c->present) return;

    out->total_samples = c->total_samples;
    out->usb_drops = c->usb_drops;
    out->wifi_drops = s_wifi_drops;
    out->storage_drops = s_storage_drops;
    out->fifo_overruns = lsm6ds_fifo_overruns(c->imu);
    out->fifo_level_max = lsm6ds_fifo_level_max(c->imu);
    out->fifo_words_read = lsm6ds_fifo_words_read(c->imu);
    out->fifo_tag_gyro = lsm6ds_fifo_tag_count(c->imu, 1);
    out->fifo_tag_xl = lsm6ds_fifo_tag_count(c->imu, 2);
    out->fifo_tag_other = out->fifo_words_read
                        - out->fifo_tag_gyro - out->fifo_tag_xl;
    out->fifo_invalid_tags = lsm6ds_fifo_invalid_tags(c->imu);
    out->fifo_stuck_events = lsm6ds_fifo_stuck_events(c->imu);
    out->sensor_resets = c->sensor_resets;
    /* 每 3 ms 一次的 stuck 重置会把 WHO_AM_I 读爆，这里只在调用时读一次。 */
    uint8_t who = 0;
    out->who_am_i = (lsm6ds_read_who_am_i(c->imu, &who) == ESP_OK) ? who : 0xEE;
    out->temp_c = c->temp_c;
    out->temp_valid = c->temp_valid;
    out->usb_stream_enabled = s_usb_en;
    out->wifi_stream_enabled = s_wifi_en;
    out->storage_enabled = s_storage_en;
}

bool data_pipeline_get_temp(int idx, float *out_c)
{
    if (idx < 0 || idx >= s_n_sensors || !s_ctx[idx].present) {
        return false;
    }
    if (!s_ctx[idx].temp_valid) {
        return false;
    }
    if (out_c) {
        *out_c = s_ctx[idx].temp_c;
    }
    return true;
}

esp_err_t data_pipeline_apply_config(uint16_t odr_hz, uint8_t accel_fs_g,
                                     uint16_t gyro_fs_dps)
{
    ESP_RETURN_ON_FALSE(s_n_sensors > 0 && s_ctx[0].present, ESP_ERR_INVALID_STATE,
                        TAG, "pipeline not initialised");

    /* Park the acquisition task so it cannot read a sample that straddles the
     * register rewrite. 10 ms is far longer than one FIFO drain. */
    s_reconfig = true;
    vTaskDelay(pdMS_TO_TICKS(10));

    esp_err_t first_err = ESP_OK;
    for (int i = 0; i < s_n_sensors; i++) {
        sensor_ctx_t *c = &s_ctx[i];
        if (!c->present) {
            continue;
        }
        esp_err_t ret = lsm6ds_apply_config(c->imu, odr_hz, accel_fs_g, gyro_fs_dps);
        if (ret != ESP_OK) {
            ESP_LOGE(TAG, "IMU%d rejected config: %s", i, esp_err_to_name(ret));
            if (first_err == ESP_OK) {
                first_err = ret;
            }
            continue;
        }
        c->usb_count = 0;          /* never emit a packet mixing two configs */
        c->fifo_ts_valid = false;  /* period changed: re-anchor the sample clock */
    }

    if (first_err == ESP_OK) {
        s_odr_hz = odr_hz;
        s_seq = 0;
    }

    s_reconfig = false;
    return first_err;
}

void data_pipeline_get_config(uint16_t *odr_hz, uint8_t *accel_fs_g,
                              uint16_t *gyro_fs_dps)
{
    if (s_n_sensors > 0 && s_ctx[0].present) {
        lsm6ds_get_config(s_ctx[0].imu, odr_hz, accel_fs_g, gyro_fs_dps);
    }
}
