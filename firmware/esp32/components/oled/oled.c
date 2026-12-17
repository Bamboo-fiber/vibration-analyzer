/* 128x64 SSD1306 / SSD1315（I2C 四针模块）最小驱动。
 *
 * 只依赖 IDF 自带的 driver/i2c_master.h，不引 esp_lcd 托管组件。
 * 显存 1024 字节按页存放：fb[page * 128 + x]，一个字节是该列的 8 行像素，
 * bit0 是最上面一行。整屏刷一次 = 8 次 I2C 事务、每页 129 字节，400 kHz 下
 * 约 25 ms；状态变化才重画，1 Hz 刷温度对采集没有压力。
 *
 * 这个组件只负责「画」，不建任务、不碰 SPI。刷屏任务由 main.c 建在 Core 0，
 * 温度由采集任务读好通过 data_pipeline_get_temp() 发布。
 */

#include "oled.h"

#include <stdio.h>
#include <string.h>

#include "driver/i2c_master.h"
#include "esp_check.h"
#include "esp_log.h"
#include "sdkconfig.h"

static const char *TAG = "oled";

#if CONFIG_IMU_OLED_ENABLE

/* SSD1315 是 132x64，128x64 模块上如果画面整体左右错 2 列、首列有噪点，
 * 把这个改成 2 即可（SSD1306 保持 0）。 */
#define OLED_COL_OFFSET  0

#define OLED_FB_SZ       (OLED_W * OLED_PAGES)
#define OLED_I2C_TIMEOUT_MS  50

static i2c_master_bus_handle_t s_bus;
static i2c_master_dev_handle_t s_dev;
static uint8_t s_fb[OLED_FB_SZ];
static bool    s_ready;

/* 5x7 字库：列优先，每列 1 字节，bit0 = 最上一行。顺序见 FONT_ORDER。
 * 只收大写字母、数字和几个符号——屏幕只显示 BOOT / IDLE / REC / T1 26.5C。 */
static const uint8_t FONT5X7[][5] = {
    { 0x00, 0x00, 0x00, 0x00, 0x00 },   /* ' ' */
    { 0x3E, 0x51, 0x49, 0x45, 0x3E },   /* '0' */
    { 0x00, 0x42, 0x7F, 0x40, 0x00 },   /* '1' */
    { 0x42, 0x61, 0x51, 0x49, 0x46 },   /* '2' */
    { 0x21, 0x41, 0x45, 0x4B, 0x31 },   /* '3' */
    { 0x18, 0x14, 0x12, 0x7F, 0x10 },   /* '4' */
    { 0x27, 0x45, 0x45, 0x45, 0x39 },   /* '5' */
    { 0x3C, 0x4A, 0x49, 0x49, 0x30 },   /* '6' */
    { 0x01, 0x71, 0x09, 0x05, 0x03 },   /* '7' */
    { 0x36, 0x49, 0x49, 0x49, 0x36 },   /* '8' */
    { 0x06, 0x49, 0x49, 0x29, 0x1E },   /* '9' */
    { 0x7E, 0x09, 0x09, 0x09, 0x7E },   /* 'A' */
    { 0x7F, 0x49, 0x49, 0x49, 0x36 },   /* 'B' */
    { 0x3E, 0x41, 0x41, 0x41, 0x22 },   /* 'C' */
    { 0x7F, 0x41, 0x41, 0x22, 0x1C },   /* 'D' */
    { 0x7F, 0x49, 0x49, 0x49, 0x41 },   /* 'E' */
    { 0x7F, 0x09, 0x09, 0x09, 0x01 },   /* 'F' */
    { 0x3E, 0x41, 0x49, 0x49, 0x3A },   /* 'G' */
    { 0x7F, 0x08, 0x08, 0x08, 0x7F },   /* 'H' */
    { 0x00, 0x41, 0x7F, 0x41, 0x00 },   /* 'I' */
    { 0x20, 0x40, 0x41, 0x3F, 0x01 },   /* 'J' */
    { 0x7F, 0x08, 0x14, 0x22, 0x41 },   /* 'K' */
    { 0x7F, 0x40, 0x40, 0x40, 0x40 },   /* 'L' */
    { 0x7F, 0x02, 0x0C, 0x02, 0x7F },   /* 'M' */
    { 0x7F, 0x02, 0x04, 0x08, 0x7F },   /* 'N' */
    { 0x3E, 0x41, 0x41, 0x41, 0x3E },   /* 'O' */
    { 0x7F, 0x09, 0x09, 0x09, 0x06 },   /* 'P' */
    { 0x3E, 0x41, 0x51, 0x21, 0x5E },   /* 'Q' */
    { 0x7F, 0x09, 0x19, 0x29, 0x46 },   /* 'R' */
    { 0x46, 0x49, 0x49, 0x49, 0x31 },   /* 'S' */
    { 0x01, 0x01, 0x7F, 0x01, 0x01 },   /* 'T' */
    { 0x3F, 0x40, 0x40, 0x40, 0x3F },   /* 'U' */
    { 0x1F, 0x20, 0x40, 0x20, 0x1F },   /* 'V' */
    { 0x7F, 0x20, 0x18, 0x20, 0x7F },   /* 'W' */
    { 0x63, 0x14, 0x08, 0x14, 0x63 },   /* 'X' */
    { 0x03, 0x04, 0x78, 0x04, 0x03 },   /* 'Y' */
    { 0x61, 0x51, 0x49, 0x45, 0x43 },   /* 'Z' */
    { 0x00, 0x60, 0x60, 0x00, 0x00 },   /* '.' */
    { 0x00, 0x36, 0x36, 0x00, 0x00 },   /* ':' */
    { 0x08, 0x08, 0x08, 0x08, 0x08 },   /* '-' */
    { 0x08, 0x08, 0x3E, 0x08, 0x08 },   /* '+' */
    { 0x63, 0x13, 0x08, 0x64, 0x63 },   /* '%' */
    { 0x60, 0x10, 0x08, 0x04, 0x03 },   /* '/' */
    { 0x40, 0x40, 0x40, 0x40, 0x40 },   /* '_' */
};

static const char FONT_ORDER[] = " 0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ.:-+%/_";

static const uint8_t *glyph_for(char c)
{
    if (c >= 'a' && c <= 'z') {
        c = (char)(c - 'a' + 'A');      /* 字库只有大写，小写直接折上去 */
    }
    const char *p = strchr(FONT_ORDER, c);
    if (p == NULL) {
        return FONT5X7[0];               /* 不认识的字当空格 */
    }
    return FONT5X7[p - FONT_ORDER];
}

/* ---- 显存操作：全部带边界检查，越界直接丢弃 ---- */

static void plot(int x, int y)
{
    if (x < 0 || x >= OLED_W || y < 0 || y >= OLED_H) {
        return;
    }
    s_fb[(y / 8) * OLED_W + x] |= (uint8_t)(1u << (y % 8));
}

static void clear_rect(int x, int y, int w, int h)
{
    for (int yy = y; yy < y + h; yy++) {
        if (yy < 0 || yy >= OLED_H) {
            continue;
        }
        for (int xx = x; xx < x + w; xx++) {
            if (xx < 0 || xx >= OLED_W) {
                continue;
            }
            s_fb[(yy / 8) * OLED_W + xx] &= (uint8_t)~(1u << (yy % 8));
        }
    }
}

static void draw_char(int x, int y_top, char c, int scale)
{
    const uint8_t *g = glyph_for(c);
    for (int col = 0; col < 5; col++) {
        uint8_t bits = g[col];
        for (int row = 0; row < 7; row++) {
            if (!(bits & (1u << row))) {
                continue;
            }
            for (int dy = 0; dy < scale; dy++) {
                for (int dx = 0; dx < scale; dx++) {
                    plot(x + col * scale + dx, y_top + row * scale + dy);
                }
            }
        }
    }
}

/* 一行文本的像素宽度（字间 1 列间隔，末尾不算）。 */
static int text_width(const char *s, int scale)
{
    int n = (int)strlen(s);
    if (n <= 0) {
        return 0;
    }
    return n * 6 * scale - scale;
}

static void draw_text_centered(int page, const char *s, int scale)
{
    int x = (OLED_W - text_width(s, scale)) / 2;
    if (x < 0) {
        x = 0;
    }
    oled_draw_text(x, page, s, scale);
}

/* ---- I2C ---- */

static esp_err_t oled_cmd(uint8_t c)
{
    uint8_t buf[2] = { 0x00, c };          /* 控制字节 0x00 = 命令 */
    return i2c_master_transmit(s_dev, buf, sizeof(buf), OLED_I2C_TIMEOUT_MS);
}

static esp_err_t oled_cmd2(uint8_t c, uint8_t v)
{
    ESP_RETURN_ON_ERROR(oled_cmd(c), TAG, "cmd 0x%02X", c);
    return oled_cmd(v);
}

esp_err_t oled_init(void)
{
    i2c_master_bus_config_t bus_cfg = {
        .i2c_port   = I2C_NUM_0,
        .sda_io_num = CONFIG_IMU_OLED_SDA_GPIO,
        .scl_io_num = CONFIG_IMU_OLED_SCL_GPIO,
        .clk_source = I2C_CLK_SRC_DEFAULT,
        .glitch_ignore_cnt = 7,
        .flags.enable_internal_pullup = true,   /* 模块自带 4.7k 时这里设不设都行 */
    };
    ESP_RETURN_ON_ERROR(i2c_new_master_bus(&bus_cfg, &s_bus), TAG, "i2c bus");

    /* 四针模块绝大多数是 0x3C，少数 0x3D（背面有跳线焊盘）。先按配置探，
     * 探不到就试另一个，省得为一块模块重新配置。 */
    uint16_t addr = CONFIG_IMU_OLED_ADDR;
    if (i2c_master_probe(s_bus, addr, OLED_I2C_TIMEOUT_MS) != ESP_OK) {
        uint16_t alt = (addr == 0x3C) ? 0x3D : 0x3C;
        if (i2c_master_probe(s_bus, alt, OLED_I2C_TIMEOUT_MS) == ESP_OK) {
            ESP_LOGW(TAG, "no ACK at 0x%02X, using 0x%02X instead", addr, alt);
            addr = alt;
        } else {
            ESP_LOGE(TAG, "no OLED at 0x%02X / 0x%02X — check SDA(GPIO%d)/SCL(GPIO%d) "
                          "wiring, 3.3V power and pull-ups",
                     addr, alt, CONFIG_IMU_OLED_SDA_GPIO, CONFIG_IMU_OLED_SCL_GPIO);
            return ESP_ERR_NOT_FOUND;
        }
    }

    i2c_device_config_t dev_cfg = {
        .dev_addr_length = I2C_ADDR_BIT_LEN_7,
        .device_address  = addr,
        .scl_speed_hz    = CONFIG_IMU_OLED_I2C_HZ,
    };
    ESP_RETURN_ON_ERROR(i2c_master_bus_add_device(s_bus, &dev_cfg, &s_dev), TAG, "i2c dev");

    /* SSD1306 / SSD1315 通用初始化序列 */
    ESP_RETURN_ON_ERROR(oled_cmd(0xAE), TAG, "display off");       /* 关显示 */
    ESP_RETURN_ON_ERROR(oled_cmd2(0xD5, 0x80), TAG, "clk div");    /* 时钟分频 */
    ESP_RETURN_ON_ERROR(oled_cmd2(0xA8, 0x3F), TAG, "mux");        /* 多路复用 63 */
    ESP_RETURN_ON_ERROR(oled_cmd2(0xD3, 0x00), TAG, "offset");     /* 显示偏移 */
    ESP_RETURN_ON_ERROR(oled_cmd(0x40), TAG, "start line");        /* 起始行 0 */
    ESP_RETURN_ON_ERROR(oled_cmd2(0x8D, 0x14), TAG, "charge pump");/* 电荷泵开，不设这句不亮 */
    ESP_RETURN_ON_ERROR(oled_cmd2(0x20, 0x00), TAG, "addr mode");  /* 水平寻址 */
    ESP_RETURN_ON_ERROR(oled_cmd(0xA1), TAG, "seg remap");         /* 段重映射 */
    ESP_RETURN_ON_ERROR(oled_cmd(0xC8), TAG, "com scan");          /* COM 反向 */
    ESP_RETURN_ON_ERROR(oled_cmd2(0xDA, 0x12), TAG, "com pins");   /* COM 引脚配置 */
    ESP_RETURN_ON_ERROR(oled_cmd2(0x81, 0xCF), TAG, "contrast");   /* 对比度 */
    ESP_RETURN_ON_ERROR(oled_cmd2(0xD9, 0xF1), TAG, "precharge");  /* 预充电 */
    ESP_RETURN_ON_ERROR(oled_cmd2(0xDB, 0x30), TAG, "vcomh");      /* VCOMH */
    ESP_RETURN_ON_ERROR(oled_cmd(0xA4), TAG, "resume ram");        /* 恢复 RAM */
    ESP_RETURN_ON_ERROR(oled_cmd(0xA6), TAG, "normal");            /* 正常显示（非反白） */
    ESP_RETURN_ON_ERROR(oled_cmd(0xAF), TAG, "display on");        /* 开显示 */

    memset(s_fb, 0, sizeof(s_fb));
    s_ready = true;
    ESP_LOGI(TAG, "SSD1306/1315 ready at 0x%02X (SDA GPIO%d, SCL GPIO%d, %d Hz)",
             addr, CONFIG_IMU_OLED_SDA_GPIO, CONFIG_IMU_OLED_SCL_GPIO, CONFIG_IMU_OLED_I2C_HZ);
    return ESP_OK;
}

bool oled_is_ready(void)
{
    return s_ready;
}

void oled_clear(void)
{
    memset(s_fb, 0, sizeof(s_fb));
}

void oled_draw_text(int x, int page, const char *s, int scale)
{
    if (s == NULL || scale < 1) {
        return;
    }
    int y_top = page * 8;
    for (const char *p = s; *p != '\0'; p++) {
        draw_char(x, y_top, *p, scale);
        x += 6 * scale;
        if (x >= OLED_W) {
            break;
        }
    }
}

void oled_draw_glyph16(int x, int page, const uint8_t *glyph)
{
    if (glyph == NULL) {
        clear_rect(x, page * 8, 16, 16);
        return;
    }
    /* 列行式 16x16：每列 2 字节，先上 8 行后下 8 行，bit0 为该字节最上一行 */
    for (int col = 0; col < 16; col++) {
        uint8_t hi = glyph[col * 2];
        uint8_t lo = glyph[col * 2 + 1];
        for (int row = 0; row < 8; row++) {
            if (hi & (1u << row)) {
                plot(x + col, page * 8 + row);
            }
            if (lo & (1u << row)) {
                plot(x + col, page * 8 + 8 + row);
            }
        }
    }
}

esp_err_t oled_flush(void)
{
    if (!s_ready) {
        return ESP_ERR_INVALID_STATE;
    }
    ESP_RETURN_ON_ERROR(oled_cmd(0x21), TAG, "col range");
    ESP_RETURN_ON_ERROR(oled_cmd((uint8_t)OLED_COL_OFFSET), TAG, "col start");
    ESP_RETURN_ON_ERROR(oled_cmd((uint8_t)(OLED_COL_OFFSET + OLED_W - 1)), TAG, "col end");
    ESP_RETURN_ON_ERROR(oled_cmd(0x22), TAG, "page range");
    ESP_RETURN_ON_ERROR(oled_cmd(0), TAG, "page start");
    ESP_RETURN_ON_ERROR(oled_cmd(OLED_PAGES - 1), TAG, "page end");

    uint8_t buf[OLED_W + 1];
    buf[0] = 0x40;                        /* 控制字节 0x40 = 数据 */
    for (int p = 0; p < OLED_PAGES; p++) {
        memcpy(&buf[1], &s_fb[p * OLED_W], OLED_W);
        ESP_RETURN_ON_ERROR(i2c_master_transmit(s_dev, buf, sizeof(buf), OLED_I2C_TIMEOUT_MS),
                            TAG, "page %d", p);
    }
    return ESP_OK;
}

/* ---- 三个现成画面 ----
 * 版面：第 0-1 页放大字状态（REC / IDLE），第 3 / 4 页两颗温度，第 6 页上位机
 * 连接状态。每个函数只清自己那一块，互不覆盖，调用方画完统一 oled_flush()。 */

void oled_show_boot(const char *fw_version)
{
    if (!s_ready) {
        return;
    }
    oled_clear();
    draw_text_centered(2, "BOOT", 2);

    char line[24];
    snprintf(line, sizeof(line), "FW %s", (fw_version != NULL) ? fw_version : "?");
    draw_text_centered(5, line, 1);
}

void oled_show_status(bool recording)
{
    if (!s_ready) {
        return;
    }
    clear_rect(0, 0, OLED_W, 16);         /* 第 0-1 页整块 */
    draw_text_centered(0, recording ? "REC" : "IDLE", 2);
}

void oled_show_temp(int idx, float temp_c, bool valid)
{
    if (!s_ready || idx < 0 || idx > 1) {
        return;
    }
    int page = 3 + idx;                   /* 0 号 → 第 3 页，1 号 → 第 4 页 */
    clear_rect(0, page * 8, OLED_W, 8);

    char line[16];
    if (!valid) {
        snprintf(line, sizeof(line), "T%d --.-C", idx + 1);
    } else {
        /* 手工做定点格式化：不依赖 newlib 的浮点 printf，省 flash */
        float v = temp_c * 10.0f;
        int t10 = (int)(v + ((v >= 0.0f) ? 0.5f : -0.5f));
        if (t10 > 9999) {
            t10 = 9999;
        } else if (t10 < -9999) {
            t10 = -9999;
        }
        const char *sign = (t10 < 0) ? "-" : "";
        if (t10 < 0) {
            t10 = -t10;
        }
        snprintf(line, sizeof(line), "T%d %s%d.%dC", idx + 1, sign, t10 / 10, t10 % 10);
    }
    oled_draw_text(16, page, line, 1);
}

void oled_show_host(bool connected)
{
    if (!s_ready) {
        return;
    }
    clear_rect(0, 6 * 8, OLED_W, 8);     /* 第 6 页整块 */
    oled_draw_text(16, 6, connected ? "HOST LINKED" : "HOST --", 1);
}

#else  /* !CONFIG_IMU_OLED_ENABLE —— 整套编译掉，调用方不用判宏 */

esp_err_t oled_init(void)                 { return ESP_ERR_NOT_SUPPORTED; }
bool      oled_is_ready(void)             { return false; }
void      oled_clear(void)                { }
void      oled_draw_text(int x, int page, const char *s, int scale)
{
    (void)x; (void)page; (void)s; (void)scale;
}
void      oled_draw_glyph16(int x, int page, const uint8_t *glyph)
{
    (void)x; (void)page; (void)glyph;
}
esp_err_t oled_flush(void)                { return ESP_ERR_NOT_SUPPORTED; }
void      oled_show_boot(const char *fw_version) { (void)fw_version; }
void      oled_show_status(bool recording)        { (void)recording; }
void      oled_show_temp(int idx, float temp_c, bool valid)
{
    (void)idx; (void)temp_c; (void)valid;
}
void      oled_show_host(bool connected)      { (void)connected; }

#endif  /* CONFIG_IMU_OLED_ENABLE */
