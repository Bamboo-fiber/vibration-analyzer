#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "nvs_flash.h"
#include "nvs.h"
#include "esp_event.h"
#include "esp_netif.h"
#include "esp_log.h"
#include "esp_timer.h"
#include "driver/gpio.h"

#include "lsm6ds.h"
#include "data_pipeline.h"
#include "usb_stream.h"
#include "wifi_udp.h"
#include "flash_logger.h"
#include "oled.h"

static const char *TAG = "main";

/* Firmware identity. Bump FW_VERSION whenever the firmware changes; the build
 * timestamp comes from the compiler so every rebuild is distinguishable. The
 * host reads this over serial to confirm which firmware is actually flashed. */
#define FW_VERSION  "2.4.0"
#define FW_BUILD    __DATE__ " " __TIME__

static void fw_print(void)
{
    printf("VER fw=%s build=" FW_BUILD "\r\n", FW_VERSION);
}

/* ------------------------------------------------------------------ *
 * Host link heartbeat.
 *
 * ESP32-S3 的 USB Serial/JTAG 外设不暴露 DTR/RTS，usb_serial_jtag_is_connected()
 * 也只能看到「USB 总线上有没有主机」，判断不出上位机有没有打开串口。所以改成
 * 由上位机每秒发一行 ping：超过 HOST_TIMEOUT_US 没收到就算断开，屏幕据此显示
 * HOST LINKED / HOST --。
 *
 * ping **故意不回显**：控制台和二进制数据流共用同一个 USB 口，回一行 PONG 会
 * 把 A5 5A 数据包搅乱。
 * ------------------------------------------------------------------ */
#define HOST_TIMEOUT_US  2500000

static volatile int64_t s_last_ping_us = 0;

static bool host_is_connected(void)
{
    int64_t last = s_last_ping_us;
    return (last != 0) && ((esp_timer_get_time() - last) < HOST_TIMEOUT_US);
}

/* 这颗传感器真的在总线上吗？
 *
 * lsm6ds_init 对 WHO_AM_I 不符只告警不报错（以前单颗调试时要的就是这个行为），
 * 所以「init 成功」不等于「硬件在」。读回 0x00 / 0xFF 或读失败就当没接：
 * 不拦住的话采集任务会去轮询一颗不存在的传感器，status 也会显示 SENSORS=2。 */
static bool imu_answers(lsm6ds_handle_t h)
{
    uint8_t who = 0;
    if (h == NULL) {
        return false;
    }
    if (lsm6ds_read_who_am_i(h, &who) != ESP_OK) {
        return false;
    }
    return (who != 0x00 && who != 0xFF);
}

/* 开机时第二颗 IMU 的探测结果，留给 status / probe 命令复述。
 * 启动日志走 UART0（GPIO43/44），USB 口上只有二进制数据流，所以排查硬件时
 * 看不到那句 warning —— 把结果存下来，随时能问。 */
static int     s_imu2_probe_ret = -1;   /* lsm6ds_init 返回值；未探测为 -1 */
static uint8_t s_imu2_probe_who = 0x00; /* 读到的 WHO_AM_I；读失败记 0x00 */

/* ------------------------------------------------------------------ *
 * Runtime configuration, persisted in NVS.
 *
 * ODR and full-scale used to be compile-time only, so every change meant a
 * rebuild + reflash and juggling the serial port between WSL and Windows.
 * They now live in NVS: the host edits them over the console and they survive
 * a power cycle. Kconfig values are only the factory defaults.
 * ------------------------------------------------------------------ */
#define CFG_NVS_NS   "imu_cfg"
#define CFG_KEY_ODR  "odr"
#define CFG_KEY_AFS  "accfs"
#define CFG_KEY_GFS  "gyrfs"
#define CFG_KEY_W_SSID  "w_ssid"
#define CFG_KEY_W_PASS  "w_pass"
#define CFG_KEY_W_IP    "w_ip"
#define CFG_KEY_W_PORT  "w_port"
#define CFG_KEY_W_BATCH "w_batch"
#define CFG_KEY_W_EN    "w_en"

static uint16_t s_cfg_odr;
static uint8_t  s_cfg_afs;
static uint16_t s_cfg_gfs;

/* Wi-Fi UDP parameters are runtime config too (same NVS namespace), so the
 * host can push them over the console without a rebuild, just like ODR/FS. */
static char s_w_ssid[32] = "MyWiFiSSID";
static char s_w_pass[64] = "MyWiFiPassword";
static char s_w_ip[64] = "192.168.1.100";
static uint16_t s_w_port = 5005;
static uint16_t s_w_batch = 20;
static bool s_w_en = false;

static void cfg_load_defaults(void)
{
    s_cfg_odr = CONFIG_IMU_ODR_HZ;
    s_cfg_afs = CONFIG_IMU_ACCEL_FS_G;
    s_cfg_gfs = CONFIG_IMU_GYRO_FS_DPS;

#ifdef CONFIG_IMU_WIFI_ENABLE
    snprintf(s_w_ssid, sizeof(s_w_ssid), "%s", CONFIG_IMU_WIFI_SSID);
    snprintf(s_w_pass, sizeof(s_w_pass), "%s", CONFIG_IMU_WIFI_PASSWORD);
    snprintf(s_w_ip, sizeof(s_w_ip), "%s", CONFIG_IMU_UDP_TARGET_IP);
    s_w_port = CONFIG_IMU_UDP_TARGET_PORT;
    s_w_batch = CONFIG_IMU_UDP_BATCH_FRAMES;
#else
    snprintf(s_w_ssid, sizeof(s_w_ssid), "%s", "MyWiFiSSID");
    snprintf(s_w_pass, sizeof(s_w_pass), "%s", "MyWiFiPassword");
    snprintf(s_w_ip, sizeof(s_w_ip), "%s", "192.168.1.100");
    s_w_port = 5005;
    s_w_batch = 20;
#endif
}

static void cfg_load_nvs(void)
{
    cfg_load_defaults();

    nvs_handle_t h;
    if (nvs_open(CFG_NVS_NS, NVS_READONLY, &h) != ESP_OK) {
        ESP_LOGI(TAG, "no stored config, using Kconfig defaults");
        return;
    }

    uint16_t odr = 0, gfs = 0;
    uint8_t  afs = 0;
    if (nvs_get_u16(h, CFG_KEY_ODR, &odr) == ESP_OK) s_cfg_odr = odr;
    if (nvs_get_u8(h, CFG_KEY_AFS, &afs) == ESP_OK)  s_cfg_afs = afs;
    if (nvs_get_u16(h, CFG_KEY_GFS, &gfs) == ESP_OK) s_cfg_gfs = gfs;

    size_t len = sizeof(s_w_ssid);
    nvs_get_str(h, CFG_KEY_W_SSID, s_w_ssid, &len);
    len = sizeof(s_w_pass);
    nvs_get_str(h, CFG_KEY_W_PASS, s_w_pass, &len);
    len = sizeof(s_w_ip);
    nvs_get_str(h, CFG_KEY_W_IP, s_w_ip, &len);
    uint16_t port = 0, batch = 0;
    uint8_t  wen = 0;
    if (nvs_get_u16(h, CFG_KEY_W_PORT, &port) == ESP_OK)  s_w_port = port;
    if (nvs_get_u16(h, CFG_KEY_W_BATCH, &batch) == ESP_OK) s_w_batch = batch;
    if (nvs_get_u8(h, CFG_KEY_W_EN, &wen) == ESP_OK)       s_w_en = (wen != 0);
    nvs_close(h);

    ESP_LOGI(TAG, "stored config: ODR=%u Hz, accel=%u g, gyro=%u dps",
             (unsigned)s_cfg_odr, (unsigned)s_cfg_afs, (unsigned)s_cfg_gfs);
    ESP_LOGI(TAG, "stored wifi: en=%u ssid=%s -> %s:%u batch=%u",
             (unsigned)s_w_en, s_w_ssid, s_w_ip, (unsigned)s_w_port,
             (unsigned)s_w_batch);
}

static esp_err_t cfg_save_nvs(void)
{
    nvs_handle_t h;
    esp_err_t ret = nvs_open(CFG_NVS_NS, NVS_READWRITE, &h);
    if (ret != ESP_OK) {
        return ret;
    }
    ret = nvs_set_u16(h, CFG_KEY_ODR, s_cfg_odr);
    if (ret == ESP_OK) ret = nvs_set_u8(h, CFG_KEY_AFS, s_cfg_afs);
    if (ret == ESP_OK) ret = nvs_set_u16(h, CFG_KEY_GFS, s_cfg_gfs);
    if (ret == ESP_OK) ret = nvs_set_str(h, CFG_KEY_W_SSID, s_w_ssid);
    if (ret == ESP_OK) ret = nvs_set_str(h, CFG_KEY_W_PASS, s_w_pass);
    if (ret == ESP_OK) ret = nvs_set_str(h, CFG_KEY_W_IP, s_w_ip);
    if (ret == ESP_OK) ret = nvs_set_u16(h, CFG_KEY_W_PORT, s_w_port);
    if (ret == ESP_OK) ret = nvs_set_u16(h, CFG_KEY_W_BATCH, s_w_batch);
    if (ret == ESP_OK) ret = nvs_set_u8(h, CFG_KEY_W_EN, s_w_en ? 1 : 0);
    if (ret == ESP_OK) ret = nvs_commit(h);
    nvs_close(h);
    return ret;
}

static void cfg_reset_nvs(void)
{
    nvs_handle_t h;
    if (nvs_open(CFG_NVS_NS, NVS_READWRITE, &h) == ESP_OK) {
        nvs_erase_all(h);
        nvs_commit(h);
        nvs_close(h);
    }
    cfg_load_defaults();
}

/* Single line, fixed key=value layout so the host can parse it out of the
 * binary stream without guessing. */
static void cfg_print(void)
{
    uint16_t odr = 0;
    uint8_t  afs = 0;
    uint16_t gfs = 0;
    data_pipeline_get_config(&odr, &afs, &gfs);
    printf("CFG odr=%u accfs=%u gyrfs=%u\r\n",
           (unsigned)odr, (unsigned)afs, (unsigned)gfs);
    printf("WIFI en=%u ssid=%s ip=%s port=%u batch=%u conn=%u\r\n",
           (unsigned)s_w_en, s_w_ssid, s_w_ip, (unsigned)s_w_port,
           (unsigned)s_w_batch, (unsigned)wifi_udp_is_connected());
    fw_print();
}

static bool cfg_apply(void)
{
    esp_err_t ret = data_pipeline_apply_config(s_cfg_odr, s_cfg_afs, s_cfg_gfs);
    if (ret != ESP_OK) {
        printf("ERR cfg apply failed: %s\r\n", esp_err_to_name(ret));
        return false;
    }
    return true;
}

/* Forward declaration (defined further down next to cfg_command). */
static bool cfg_parse_u32(const char *tok, uint32_t max, uint32_t *out);

/* Push the current Wi-Fi settings into the transport. When disabled we only
 * stop streaming; the parameters are still kept in NVS for next boot. */
static bool wifi_apply(void)
{
    if (!s_w_en) {
        wifi_udp_set_enable(false);
        return true;
    }
    wifi_udp_config_t wc = {
        .ssid         = s_w_ssid,
        .password     = s_w_pass,
        .target_ip    = s_w_ip,
        .target_port  = s_w_port,
        .batch_frames = s_w_batch,
    };
    esp_err_t ret = wifi_udp_apply_config(&wc);
    if (ret != ESP_OK) {
        printf("ERR wifi apply failed: %s\r\n", esp_err_to_name(ret));
        return false;
    }
    wifi_udp_set_enable(true);
    return true;
}

/* args is everything after "wifi ". Tokens are space separated:
 *   wifi ssid <name>
 *   wifi pass <password>          (may be empty for open networks)
 *   wifi ip <a.b.c.d>
 *   wifi port <1-65535>
 *   wifi batch <1-40>
 *   wifi enable <0|1>
 *   wifi save                     (persist to NVS)
 *   wifi reset                    (back to build defaults)
 */
static void wifi_command(const char *args)
{
    while (*args == ' ') args++;

    if (*args == '\0') {
        cfg_print();
        return;
    }

    char key[16] = {0};
    int consumed = 0;
    if (sscanf(args, "%15s%n", key, &consumed) != 1) {
        printf("ERR wifi: bad syntax\r\n");
        return;
    }
    const char *rest = args + consumed;
    while (*rest == ' ') rest++;

    /* Atomic push: wifi set ssid|pass|ip|port|batch|enable
     * All six fields in one command so the transport applies once, avoiding
     * repeated set_config() calls while STA is CONNECTING. '|' is the field
     * separator; password may be empty but may not contain '|'. */
    if (strcmp(key, "set") == 0) {
        char buf[256] = {0};
        strncpy(buf, rest, sizeof(buf) - 1);
        size_t bl = strlen(buf);
        while (bl > 0 && (buf[bl - 1] == '\r' || buf[bl - 1] == '\n')) {
            buf[--bl] = '\0';
        }
        char *f[6] = {0};
        int nf = 0;
        char *p = buf;
        f[nf++] = p;
        while (*p && nf < 6) {
            if (*p == '|') { *p = '\0'; f[nf++] = p + 1; }
            p++;
        }
        if (nf != 6) {
            printf("ERR wifi set: need ssid|pass|ip|port|batch|enable\r\n");
            return;
        }
        uint32_t port = 0, batch = 0, en = 0;
        bool ok = cfg_parse_u32(f[3], 65535, &port) &&
                  cfg_parse_u32(f[4], 40, &batch) &&
                  cfg_parse_u32(f[5], 1, &en) &&
                  port >= 1 && batch >= 1 && *f[0] != '\0';
        if (!ok) {
            printf("ERR wifi set: bad port/batch/enable or empty ssid\r\n");
            return;
        }
        snprintf(s_w_ssid, sizeof(s_w_ssid), "%s", f[0]);
        snprintf(s_w_pass, sizeof(s_w_pass), "%s", f[1]);
        snprintf(s_w_ip, sizeof(s_w_ip), "%s", f[2]);
        s_w_port = (uint16_t)port;
        s_w_batch = (uint16_t)batch;
        s_w_en = (en != 0);
        if (!wifi_apply()) return;
        esp_err_t ret = cfg_save_nvs();
        printf(ret == ESP_OK ? "OK wifi set applied\r\n" : "ERR wifi save: %s\r\n",
               esp_err_to_name(ret));
        cfg_print();
        return;
    }

    if (strcmp(key, "ssid") == 0 || strcmp(key, "pass") == 0 ||
        strcmp(key, "ip") == 0) {
        /* Empty password is valid for open networks; other keys need a value. */
        if (*rest == '\0' && strcmp(key, "pass") != 0) {
            printf("ERR wifi %s: value required\r\n", key);
            return;
        }
        /* Strip a trailing CR if the raw line sneaks in. */
        char tmp[64] = {0};
        strncpy(tmp, rest, sizeof(tmp) - 1);
        size_t tl = strlen(tmp);
        while (tl > 0 && (tmp[tl - 1] == '\r' || tmp[tl - 1] == '\n')) {
            tmp[--tl] = '\0';
        }
        if (strcmp(key, "ssid") == 0) {
            snprintf(s_w_ssid, sizeof(s_w_ssid), "%s", tmp);
        } else if (strcmp(key, "pass") == 0) {
            snprintf(s_w_pass, sizeof(s_w_pass), "%s", tmp);
        } else {
            snprintf(s_w_ip, sizeof(s_w_ip), "%s", tmp);
        }
    } else if (strcmp(key, "port") == 0 || strcmp(key, "batch") == 0 ||
               strcmp(key, "enable") == 0) {
        uint32_t v = 0;
        uint32_t max = (strcmp(key, "port") == 0) ? 65535
                     : (strcmp(key, "batch") == 0) ? 40 : 1;
        if (strcmp(key, "enable") == 0) max = 1;
        if (!cfg_parse_u32(rest, max, &v)) {
            printf("ERR wifi %s: expected integer 0-%u\r\n", key, (unsigned)max);
            return;
        }
        if ((strcmp(key, "port") == 0 || strcmp(key, "batch") == 0) && v == 0) {
            printf("ERR wifi %s: must be >= 1\r\n", key);
            return;
        }
        if (strcmp(key, "port") == 0)       s_w_port = (uint16_t)v;
        else if (strcmp(key, "batch") == 0) s_w_batch = (uint16_t)v;
        else                                s_w_en = (v != 0);
    } else if (strcmp(key, "save") == 0) {
        esp_err_t ret = cfg_save_nvs();
        printf(ret == ESP_OK ? "OK wifi saved\r\n" : "ERR wifi save: %s\r\n",
               esp_err_to_name(ret));
        return;
    } else if (strcmp(key, "reset") == 0) {
        cfg_load_defaults();
        cfg_save_nvs();
        printf("OK wifi reset to build defaults\r\n");
    } else {
        printf("ERR wifi: unknown key '%s'\r\n", key);
        return;
    }

    /* Apply immediately and persist, so a power cycle keeps the settings. */
    if (!wifi_apply()) {
        return;
    }
    esp_err_t ret = cfg_save_nvs();
    if (ret != ESP_OK) {
        printf("ERR wifi save: %s\r\n", esp_err_to_name(ret));
    }
    printf("OK wifi applied\r\n");
    cfg_print();
}

static bool cfg_parse_u32(const char *tok, uint32_t max, uint32_t *out)
{
    if (!tok || *tok == '\0') {
        return false;
    }
    char *end = NULL;
    unsigned long v = strtoul(tok, &end, 10);
    if (end == tok || *end != '\0' || v > max) {
        return false;
    }
    *out = (uint32_t)v;
    return true;
}

/* args is everything after "cfg ". */
static void cfg_command(const char *args)
{
    while (*args == ' ') {
        args++;
    }

    if (*args == '\0') {
        cfg_print();
        return;
    }

    char key[16] = {0};
    int consumed = 0;
    if (sscanf(args, "%15s%n", key, &consumed) != 1) {
        printf("ERR cfg: bad syntax\r\n");
        return;
    }
    const char *rest = args + consumed;
    while (*rest == ' ') {
        rest++;
    }

    if (strcmp(key, "set") == 0) {
        /* cfg set <odr> <accfs> <gyrfs> -- change all three in one go */
        char a[16] = {0}, b[16] = {0}, c[16] = {0};
        if (sscanf(rest, "%15s %15s %15s", a, b, c) != 3) {
            printf("ERR cfg set: expected <odr> <accfs> <gyrfs>\r\n");
            return;
        }
        uint32_t odr = 0, afs = 0, gfs = 0;
        if (!cfg_parse_u32(a, 65535, &odr) || !cfg_parse_u32(b, 255, &afs) ||
            !cfg_parse_u32(c, 65535, &gfs)) {
            printf("ERR cfg set: values must be non-negative integers\r\n");
            return;
        }
        uint16_t keep_odr = s_cfg_odr, keep_gfs = s_cfg_gfs;
        uint8_t  keep_afs = s_cfg_afs;
        s_cfg_odr = (uint16_t)odr;
        s_cfg_afs = (uint8_t)afs;
        s_cfg_gfs = (uint16_t)gfs;
        if (!cfg_apply()) {
            /* Sensor rejected it (bad step): restore the previous values. */
            s_cfg_odr = keep_odr;
            s_cfg_afs = keep_afs;
            s_cfg_gfs = keep_gfs;
            return;
        }
    } else if (strcmp(key, "odr") == 0 || strcmp(key, "accfs") == 0 ||
               strcmp(key, "gyrfs") == 0) {
        uint32_t v = 0;
        if (!cfg_parse_u32(rest, 65535, &v)) {
            printf("ERR cfg %s: expected a non-negative integer\r\n", key);
            return;
        }
        uint16_t keep_odr = s_cfg_odr, keep_gfs = s_cfg_gfs;
        uint8_t  keep_afs = s_cfg_afs;
        if (strcmp(key, "odr") == 0) {
            s_cfg_odr = (uint16_t)v;
        } else if (strcmp(key, "accfs") == 0) {
            if (v > 255) {
                printf("ERR cfg accfs: out of range\r\n");
                return;
            }
            s_cfg_afs = (uint8_t)v;
        } else {
            s_cfg_gfs = (uint16_t)v;
        }
        if (!cfg_apply()) {
            s_cfg_odr = keep_odr;
            s_cfg_afs = keep_afs;
            s_cfg_gfs = keep_gfs;
            return;
        }
    } else if (strcmp(key, "save") == 0) {
        esp_err_t ret = cfg_save_nvs();
        printf(ret == ESP_OK ? "OK cfg saved\r\n" : "ERR cfg save: %s\r\n",
               esp_err_to_name(ret));
        return;
    } else if (strcmp(key, "reset") == 0) {
        cfg_reset_nvs();
        if (!cfg_apply()) {
            return;
        }
        printf("OK cfg reset to build defaults\r\n");
        cfg_print();
        return;
    } else {
        printf("ERR cfg: unknown key '%s'\r\n", key);
        return;
    }

    esp_err_t ret = cfg_save_nvs();
    if (ret != ESP_OK) {
        printf("ERR cfg save: %s\r\n", esp_err_to_name(ret));
    }
    printf("OK cfg applied\r\n");
    cfg_print();
}

static lsm6ds_model_t get_configured_imu_model(void)
{
#if defined(CONFIG_IMU_CHIP_LSM6DS3)
    return LSM6DS_MODEL_DS3;
#elif defined(CONFIG_IMU_CHIP_LSM6DSV)
    return LSM6DS_MODEL_DSV;
#else
    return LSM6DS_MODEL_DSO;
#endif
}

#ifdef CONFIG_IMU2_ENABLE
/* 开机时实际带了几颗，probe 用它判断要不要重新探测。 */
static int s_n_imus = 1;

/* 重新探测第二颗 IMU（SPI3），只读不接管。
 *
 * 排查接线时最有用的一句信息：init 失败、还是 init 成功但 WHO_AM_I 读回空。
 * 前者多半是 CS/MISO 没接对，后者通常是 MISO 悬空或没共地。烧录口（USB）上看
 * 不到启动日志，所以把这件事做成随时能问的命令。
 *
 * 只在第二颗没被采集接管时允许跑：已经在采集中途重 init 会把 FIFO 配置清掉。 */
static void imu2_probe(void)
{
    if (s_n_imus >= 2) {
        printf("IMU2 already running in the pipeline — nothing to probe.\n");
        return;
    }

    lsm6ds_config_t cfg2 = {
        .spi_host     = (CONFIG_IMU2_SPI_HOST == 3) ? SPI3_HOST : SPI2_HOST,
        .mosi_gpio    = CONFIG_IMU2_SPI_MOSI_GPIO,
        .miso_gpio    = CONFIG_IMU2_SPI_MISO_GPIO,
        .sclk_gpio    = CONFIG_IMU2_SPI_SCLK_GPIO,
        .cs_gpio      = CONFIG_IMU2_SPI_CS_GPIO,
        .int1_gpio    = CONFIG_IMU2_INT1_GPIO,
        .spi_clock_hz = CONFIG_IMU_SPI_CLOCK_MHZ * 1000 * 1000,
        .model        = get_configured_imu_model(),
        .odr_hz       = s_cfg_odr,
        .accel_fs_g   = s_cfg_afs,
        .gyro_fs_dps  = s_cfg_gfs,
    };

    printf("IMU2 probe: SPI%d SCLK=%d MOSI=%d MISO=%d CS=%d\n",
           CONFIG_IMU2_SPI_HOST, CONFIG_IMU2_SPI_SCLK_GPIO, CONFIG_IMU2_SPI_MOSI_GPIO,
           CONFIG_IMU2_SPI_MISO_GPIO, CONFIG_IMU2_SPI_CS_GPIO);

    lsm6ds_handle_t h = NULL;
    esp_err_t ret = lsm6ds_init(&cfg2, &h);
    printf("IMU2 probe: lsm6ds_init = %s\n", esp_err_to_name(ret));

    if (ret == ESP_OK && h != NULL) {
        uint8_t who = 0;
        esp_err_t wr = lsm6ds_read_who_am_i(h, &who);
        printf("IMU2 probe: WHO_AM_I read = %s, value = 0x%02X\n",
               esp_err_to_name(wr), who);
        if (wr != ESP_OK) {
            printf("  -> SPI read failed: check MISO (GPIO%d) and CS (GPIO%d).\n",
                   CONFIG_IMU2_SPI_MISO_GPIO, CONFIG_IMU2_SPI_CS_GPIO);
        } else if (who == 0x00 || who == 0xFF) {
            printf("  -> bus reads all-0/all-1: MISO not driven. Check MISO wiring,\n"
                   "     common GND, and 3.3V on the second sensor.\n");
        } else {
            printf("  -> sensor answers. Power-cycle (or reset) to start capturing it.\n");
        }
        lsm6ds_deinit(h);
    } else {
        printf("  -> init failed before WHO_AM_I: check CS (GPIO%d) and SPI bus pins.\n",
               CONFIG_IMU2_SPI_CS_GPIO);
    }
}

/* 引脚电平诊断：把 SPI3 四个脚当普通 GPIO 读一遍。
 *
 * WHO_AM_I 读回全 0 有两种完全不同的原因，光看寄存器值分不出来：
 *   - MISO 悬空（线没接/接错）：引脚没有驱动源，靠内部上下拉读到的值会跟着
 *     我们给的上下拉走；
 *   - MISO 被拉死（短路、没供电、共地没接）：读到的值不随上下拉变化。
 * 这里分别开内部上拉和下拉各读一次，两者读数不同说明引脚是浮空的，相同说明
 * 外部有东西在驱动它。
 *
 * 只在第二颗没被采集接管时允许跑。跑完会把引脚留给下一次 probe 重新配置。 */
static void imu2_pin_test(void)
{
    if (s_n_imus >= 2) {
        printf("IMU2 already running in the pipeline — skipping pin test.\n");
        return;
    }

    struct { const char *name; int gpio; } pins[4] = {
        { "SCLK", CONFIG_IMU2_SPI_SCLK_GPIO },
        { "MOSI", CONFIG_IMU2_SPI_MOSI_GPIO },
        { "MISO", CONFIG_IMU2_SPI_MISO_GPIO },
        { "CS  ", CONFIG_IMU2_SPI_CS_GPIO   },
    };

    printf("IMU2 pin test (SPI3 pins read as plain GPIO):\n");
    for (int i = 0; i < 4; i++) {
        int g = pins[i].gpio;
        gpio_set_direction(g, GPIO_MODE_INPUT);

        gpio_set_pull_mode(g, GPIO_PULLUP_ONLY);
        vTaskDelay(pdMS_TO_TICKS(5));
        int up = gpio_get_level(g);

        gpio_set_pull_mode(g, GPIO_PULLDOWN_ONLY);
        vTaskDelay(pdMS_TO_TICKS(5));
        int dn = gpio_get_level(g);

        const char *verdict;
        if (up == 1 && dn == 0) {
            verdict = "floating (follows pull-up/pull-down) — likely not connected";
        } else if (up == 0 && dn == 0) {
            verdict = "held LOW — shorted to GND, or sensor unpowered / no common ground";
        } else {
            verdict = "held HIGH — driven by something (sensor SDO or a pull-up)";
        }
        printf("  %s GPIO%-2d  pull-up=%d  pull-down=%d  -> %s\n",
               pins[i].name, g, up, dn, verdict);

        gpio_set_pull_mode(g, GPIO_FLOATING);
        gpio_reset_pin(g);
    }
    printf("  (MISO held LOW or floating both point at the MISO/SDO wire;\n"
           "   MISO held HIGH with a real sensor means it is alive but CS never asserts.)\n");
}
#endif

static void print_help(void)
{
    printf("\n=== ESP32-S3 IMU DAQ Console ===\n"
           "  start [filename]       Start local Flash recording\n"
           "  stop                   Stop local Flash recording\n"
           "  stream usb on|off      Toggle USB binary streaming\n"
           "  stream wifi on|off     Toggle Wi-Fi UDP streaming\n"
           "  cfg                    Show the live sensor configuration\n"
           "  cfg odr <hz>           Sample rate: 104/208/416/833/1666/3332/6664\n"
           "  cfg accfs <g>          Accel range: 2/4/8/16\n"
           "  cfg gyrfs <dps>        Gyro range: 250/500/1000/2000\n"
           "  cfg set <odr> <accfs> <gyrfs>   Set all three in one command\n"
           "  cfg reset              Restore the build-time defaults\n"
           "  wifi                   Show Wi-Fi UDP configuration\n"
           "  wifi set a|b|c|p|n|e   Set all: ssid|pass|ip|port|batch|enable\n"
           "  wifi ssid <name>       Set SSID\n"
           "  wifi pass <password>   Set password\n"
           "  wifi ip <a.b.c.d>      UDP target host IP\n"
           "  wifi port <1-65535>    UDP target port\n"
           "  wifi batch <1-40>      Frames per datagram\n"
           "  wifi enable <0|1>      Turn Wi-Fi UDP streaming on/off\n"
           "  wifi save / reset      Persist / restore defaults\n"
           "  ls                     List stored files\n"
           "  rm <filename>          Remove stored file\n"
           "  dump <filename>        Dump binary file to stdout\n"
           "  status                 Show pipeline statistics (one block per sensor)\n"
           "  probe                  Re-probe the second IMU on SPI3 and report what answered\n"
           "  probe pins             Read the SPI3 pins as plain GPIO (floating vs held)\n"
           "  ping                   Host heartbeat (silent: no reply, keeps the stream clean)\n"
           "  ver                    Show firmware version and build time\n"
           "  help                   Show this help\n"
           "\n"
           "cfg changes take effect immediately and are stored in NVS,\n"
           "so no rebuild and no reflash is needed.\n\n");
}

static void print_sensor_status(int i)
{
    data_pipeline_stats_t st;
    data_pipeline_get_stats(i, &st);
    if (!st.present) {
        printf("IMU%d not present\n", i);
        return;
    }
    printf("IMU%d Samples=%lu | USB=%s(drop=%lu) | WiFi=%s(conn=%d,drop=%lu) | Rec=%s(drop=%lu) | FIFO_OVR=%lu lvl_max=%d\n",
           i,
           (unsigned long)st.total_samples,
           st.usb_stream_enabled ? "ON" : "OFF", (unsigned long)st.usb_drops,
           st.wifi_stream_enabled ? "ON" : "OFF", wifi_udp_is_connected(), (unsigned long)st.wifi_drops,
           st.storage_enabled ? "ON" : "OFF", (unsigned long)st.storage_drops,
           (unsigned long)st.fifo_overruns, st.fifo_level_max);
    printf("IMU%d FIFO words=%lu | tag_GYRO=%lu tag_XL=%lu tag_other=%lu\n",
           i,
           (unsigned long)st.fifo_words_read,
           (unsigned long)st.fifo_tag_gyro,
           (unsigned long)st.fifo_tag_xl,
           (unsigned long)st.fifo_tag_other);
    printf("IMU%d RECOVERY stuck=%lu invalid_tag=%lu sensor_resets=%lu | WHO_AM_I=0x%02X\n",
           i,
           (unsigned long)st.fifo_stuck_events,
           (unsigned long)st.fifo_invalid_tags,
           (unsigned long)st.sensor_resets,
           (unsigned)st.who_am_i);
    /* 定点打印温度：不依赖 newlib 的浮点 printf */
    if (st.temp_valid) {
        int t10 = (int)(st.temp_c * 10.0f + ((st.temp_c >= 0.0f) ? 0.5f : -0.5f));
        printf("IMU%d TEMP=%d.%d C\n", i, t10 / 10, abs(t10 % 10));
    } else {
        printf("IMU%d TEMP=--.-\n", i);
    }
}

static void handle_command(char *line)
{
    /* Strip trailing newline/CR */
    size_t len = strlen(line);
    while (len > 0 && (line[len - 1] == '\n' || line[len - 1] == '\r')) {
        line[--len] = '\0';
    }
    if (len == 0) {
        return;
    }

    if (strncmp(line, "start", 5) == 0) {
        const char *fname = (len > 6 && line[5] == ' ') ? &line[6] : NULL;
        flash_logger_start_recording(fname);
    } else if (strcmp(line, "stop") == 0) {
        flash_logger_stop_recording();
    } else if (strcmp(line, "stream usb on") == 0) {
        usb_stream_set_enable(true);
        printf("USB stream ON\n");
    } else if (strcmp(line, "stream usb off") == 0) {
        usb_stream_set_enable(false);
        printf("USB stream OFF\n");
    } else if (strcmp(line, "stream wifi on") == 0) {
        wifi_udp_set_enable(true);
        printf("Wi-Fi UDP stream ON\n");
    } else if (strcmp(line, "stream wifi off") == 0) {
        wifi_udp_set_enable(false);
        printf("Wi-Fi UDP stream OFF\n");
    } else if (strncmp(line, "cfg", 3) == 0 &&
               (len == 3 || line[3] == ' ')) {
        cfg_command(&line[3]);
    } else if (strncmp(line, "wifi", 4) == 0 &&
               (len == 4 || line[4] == ' ')) {
        wifi_command(&line[4]);
    } else if (strcmp(line, "ls") == 0) {
        flash_logger_list_files();
    } else if (strncmp(line, "rm ", 3) == 0) {
        flash_logger_remove_file(&line[3]);
    } else if (strncmp(line, "dump ", 5) == 0) {
        flash_logger_dump_file(&line[5]);
    } else if (strcmp(line, "status") == 0) {
        int n = data_pipeline_sensor_count();
        printf("SENSORS=%d\n", n);
        for (int i = 0; i < n; i++) {
            print_sensor_status(i);
        }
        int64_t last = s_last_ping_us;
        if (last == 0) {
            printf("HOST=-- (no ping yet)\n");
        } else {
            long long age_ms = (long long)((esp_timer_get_time() - last) / 1000);
            printf("HOST=%s (last ping %lld ms ago)\n",
                   host_is_connected() ? "LINKED" : "--", age_ms);
        }
#ifdef CONFIG_IMU2_ENABLE
        if (s_n_imus < 2) {
            printf("IMU2 boot probe: init=%s WHO_AM_I=0x%02X (not in use — run 'probe' to retry)\n",
                   (s_imu2_probe_ret < 0) ? "not attempted" : esp_err_to_name((esp_err_t)s_imu2_probe_ret),
                   s_imu2_probe_who);
        }
#endif
    } else if (strcmp(line, "ping") == 0) {
        /* 静默：只记时间戳，不回显任何东西（见文件头的说明）。 */
        s_last_ping_us = esp_timer_get_time();
#ifdef CONFIG_IMU2_ENABLE
    } else if (strcmp(line, "probe") == 0) {
        imu2_probe();
    } else if (strcmp(line, "probe pins") == 0) {
        imu2_pin_test();
#endif
    } else if (strcmp(line, "ver") == 0) {
        fw_print();
    } else if (strcmp(line, "help") == 0) {
        print_help();
    } else {
        printf("Unknown command: '%s' (type 'help')\n", line);
    }
}

static void cmd_console_task(void *arg)
{
    char line[128];
    print_help();
    while (1) {
        if (fgets(line, sizeof(line), stdin) != NULL) {
            handle_command(line);
        } else {
            vTaskDelay(pdMS_TO_TICKS(50));
        }
    }
}

/* 屏幕只当状态指示器：BOOT → IDLE / REC，外加两颗传感器的温度。
 * 跑在 Core 0、优先级 1（低于 usb_stream 的 5 和 cmd_console 的 3），且一行
 * SPI 都不碰——温度由采集任务读好发布，这里只读 volatile 值；"是否在采集"
 * 用 data_pipeline_is_streaming()，同样不占总线。状态变化才重画，温度 1 Hz。 */
static void oled_task(void *arg)
{
    (void)arg;
    bool last_rec = false;
    bool status_drawn = false;
    bool last_host = false;
    bool host_drawn = false;
    int64_t last_temp_us = 0;

    oled_show_boot(FW_VERSION);
    oled_flush();
    vTaskDelay(pdMS_TO_TICKS(1500));

    while (1) {
        bool rec = data_pipeline_is_streaming();
        bool dirty = false;

        if (!status_drawn || rec != last_rec) {
            oled_show_status(rec);
            last_rec = rec;
            status_drawn = true;
            dirty = true;
        }

        /* 上位机是否还连着：只看心跳时间戳，不碰串口、不碰 SPI。 */
        bool host = host_is_connected();
        if (!host_drawn || host != last_host) {
            oled_show_host(host);
            last_host = host;
            host_drawn = true;
            dirty = true;
        }

        int64_t now = esp_timer_get_time();
        if (now - last_temp_us >= 1000000) {
            last_temp_us = now;
            int n = data_pipeline_sensor_count();
            for (int i = 0; i < 2; i++) {
                float t = 0.0f;
                bool ok = (i < n) && data_pipeline_get_temp(i, &t);
                oled_show_temp(i, t, ok);
            }
            dirty = true;
        }

        if (dirty) {
            oled_flush();     /* 8 次 I2C 事务，400 kHz 下约 25 ms */
        }
        vTaskDelay(pdMS_TO_TICKS(200));
    }
}

void app_main(void)
{
    ESP_LOGI(TAG, "Starting ESP32-S3 6-Axis IMU DAQ");
    fw_print();

    /* 1. NVS & Network base */
    esp_err_t ret = nvs_flash_init();
    if (ret == ESP_ERR_NVS_NO_FREE_PAGES || ret == ESP_ERR_NVS_NEW_VERSION_FOUND) {
        ESP_ERROR_CHECK(nvs_flash_erase());
        ret = nvs_flash_init();
    }
    ESP_ERROR_CHECK(ret);
    ESP_ERROR_CHECK(esp_netif_init());
    ESP_ERROR_CHECK(esp_event_loop_create_default());

    /* Stored config wins over the build-time defaults. */
    cfg_load_nvs();

    /* 2. LSM6DS SPI IMU init —— 第一颗在 SPI2，第二颗（可选）独占另一条总线 */
    lsm6ds_handle_t imus[DATA_PIPELINE_MAX_SENSORS] = { NULL, NULL };
    int n_imus = 0;

    lsm6ds_config_t imu_cfg = {
        .spi_host     = SPI2_HOST,
        .mosi_gpio    = CONFIG_IMU_SPI_MOSI_GPIO,
        .miso_gpio    = CONFIG_IMU_SPI_MISO_GPIO,
        .sclk_gpio    = CONFIG_IMU_SPI_SCLK_GPIO,
        .cs_gpio      = CONFIG_IMU_SPI_CS_GPIO,
        .int1_gpio    = CONFIG_IMU_INT1_GPIO,
        .spi_clock_hz = CONFIG_IMU_SPI_CLOCK_MHZ * 1000 * 1000,
        .model        = get_configured_imu_model(),
        .odr_hz       = s_cfg_odr,
        .accel_fs_g   = s_cfg_afs,
        .gyro_fs_dps  = s_cfg_gfs,
    };

    ESP_ERROR_CHECK(lsm6ds_init(&imu_cfg, &imus[0]));
    n_imus = 1;

#ifdef CONFIG_IMU2_ENABLE
    {
        lsm6ds_config_t cfg2 = imu_cfg;
        cfg2.spi_host  = (CONFIG_IMU2_SPI_HOST == 3) ? SPI3_HOST : SPI2_HOST;
        cfg2.mosi_gpio = CONFIG_IMU2_SPI_MOSI_GPIO;
        cfg2.miso_gpio = CONFIG_IMU2_SPI_MISO_GPIO;
        cfg2.sclk_gpio = CONFIG_IMU2_SPI_SCLK_GPIO;
        cfg2.cs_gpio   = CONFIG_IMU2_SPI_CS_GPIO;
        cfg2.int1_gpio = CONFIG_IMU2_INT1_GPIO;

        esp_err_t ret2 = lsm6ds_init(&cfg2, &imus[1]);
        uint8_t who2 = 0;
        bool who2_ok = (ret2 == ESP_OK) && (lsm6ds_read_who_am_i(imus[1], &who2) == ESP_OK);
        s_imu2_probe_ret = (int)ret2;
        s_imu2_probe_who = who2_ok ? who2 : 0x00;

        if (ret2 == ESP_OK && imu_answers(imus[1])) {
            n_imus = 2;
            s_n_imus = 2;
            ESP_LOGI(TAG, "second IMU on SPI%d (SCLK=%d MOSI=%d MISO=%d CS=%d)",
                     CONFIG_IMU2_SPI_HOST, CONFIG_IMU2_SPI_SCLK_GPIO,
                     CONFIG_IMU2_SPI_MOSI_GPIO, CONFIG_IMU2_SPI_MISO_GPIO,
                     CONFIG_IMU2_SPI_CS_GPIO);
        } else {
            /* 第二颗没接好不算致命：固件照常带第一颗跑，status 会显示 SENSORS=1，
             * 屏幕上第二行温度是 --.-。接好线重新上电即可，不需要改配置。 */
            if (ret2 == ESP_OK) {
                ESP_LOGW(TAG, "second IMU did not answer WHO_AM_I — check SPI%d wiring "
                              "(SCLK=%d MOSI=%d MISO=%d CS=%d) and 3.3V/GND",
                         CONFIG_IMU2_SPI_HOST, CONFIG_IMU2_SPI_SCLK_GPIO,
                         CONFIG_IMU2_SPI_MOSI_GPIO, CONFIG_IMU2_SPI_MISO_GPIO,
                         CONFIG_IMU2_SPI_CS_GPIO);
            } else {
                ESP_LOGW(TAG, "second IMU not available (%s) — running with one sensor",
                         esp_err_to_name(ret2));
            }
            /* init 成功但芯片不应答时，句柄和 SPI 设备还挂在总线上：必须摘掉，
             * 否则 probe 再探测会撞上"设备已存在"，重新接线后也认不出来。 */
            if (imus[1] != NULL) {
                lsm6ds_deinit(imus[1]);
            }
            imus[1] = NULL;
        }
    }
#endif

    /* 3. Data pipeline (Core 1) */
    bool use_drdy = (CONFIG_IMU_INT1_GPIO >= 0);
    ESP_ERROR_CHECK(data_pipeline_init(imus, n_imus, s_cfg_odr, use_drdy));
    ESP_ERROR_CHECK(data_pipeline_start());

    /* 4. Local Flash LittleFS storage (Core 0) */
    ESP_ERROR_CHECK(flash_logger_init(CONFIG_IMU_STORAGE_MOUNT_POINT, CONFIG_IMU_STORAGE_FLUSH_BYTES));

    /* 5. Real-time USB stream (Core 0) */
#ifdef CONFIG_IMU_USB_STREAM_DEFAULT_ON
    ESP_ERROR_CHECK(usb_stream_start(true));
#else
    ESP_ERROR_CHECK(usb_stream_start(false));
#endif

    /* 6. Real-time Wi-Fi UDP stream (Core 0).
     * WiFi support is compiled in when CONFIG_IMU_WIFI_ENABLE was set at build
     * time; whether it actually starts is a runtime (NVS) decision pushed from
     * the host with `wifi enable 1`, so no reflash is needed to turn it on. */
#ifdef CONFIG_IMU_WIFI_ENABLE
    wifi_apply();
#endif

    /* 7. Console command task (Core 0) */
    xTaskCreatePinnedToCore(cmd_console_task, "cmd_console", 4096, NULL, 3, NULL, 0);

    /* 8. OLED status display (Core 0, priority 1 — below every transport task).
     * 没有屏就跳过，不影响采集。 */
    if (oled_init() == ESP_OK) {
        xTaskCreatePinnedToCore(oled_task, "oled", 3072, NULL, 1, NULL, 0);
    } else {
        ESP_LOGW(TAG, "no OLED found — status display disabled");
    }
}
