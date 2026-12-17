#pragma once

/* 128x64 SSD1306 / SSD1315 OLED（I2C 四针模块）最小驱动。
 *
 * 只做三件事：初始化、往显存里画 5x7 文本、整屏刷出去。不引 esp_lcd 那一套
 * 托管组件——需求只有「显示几行字」，引组件和显存管理纯属负担。
 *
 * 显存 1024 字节，按页存放：fb[page * 128 + x]，一个字节是该列 8 行像素，
 * bit0 是最上面一行。整屏刷一次是 8 次 I2C 事务、每页 129 字节，400 kHz 下
 * 约 25 ms；状态变化才重画，1 Hz 刷温度完全没压力。
 *
 * 中文字模留了接口（oled_draw_glyph16），目前只用 ASCII。要上中文时把
 * PCtoLCD2002 取出来的 16x16 点阵（阴码、列行式、C51）填进 CN_FONT 即可。
 */

#include <stdbool.h>
#include <stdint.h>
#include "esp_err.h"

#ifdef __cplusplus
extern "C" {
#endif

#define OLED_W       128
#define OLED_H       64
#define OLED_PAGES   (OLED_H / 8)

/* 初始化 I2C 总线并跑一遍 SSD1306 初始化序列。成功返回 ESP_OK。
 * 未编译进 OLED（CONFIG_IMU_OLED_ENABLE 没开）时返回 ESP_ERR_NOT_SUPPORTED。 */
esp_err_t oled_init(void);

bool oled_is_ready(void);

/* 清空显存（不刷屏）。 */
void oled_clear(void);

/* 在 (x, page) 处画一行 5x7 文本；scale=2 时字宽高各放大一倍（占 2 页高）。
 * 超出屏幕的部分直接丢弃，不会越界写。 */
void oled_draw_text(int x, int page, const char *s, int scale);

/* 16x16 点阵字模接口：glyph 指向 32 字节（列行式，bit0 为最上一行）。
 * 传入 NULL 等于清掉那个位置。中文上线后由调用方传入取模数组。 */
void oled_draw_glyph16(int x, int page, const uint8_t *glyph);

/* 把显存整屏刷出去。 */
esp_err_t oled_flush(void);

/* ---- 三个现成画面 ---- */

/* 开机画面：大字 BOOT + 固件版本。 */
void oled_show_boot(const char *fw_version);

/* 状态行：大字 REC（采集中）/ IDLE（待机）。 */
void oled_show_status(bool recording);

/* 第 idx 颗传感器的温度，固定画在第 3 / 4 页。valid 为 false 时显示 --.-。 */
void oled_show_temp(int idx, float temp_c, bool valid);

/* 上位机连接状态，固定画在第 6 页：HOST LINKED / HOST --。
 * 由调用方根据心跳时间戳判断，这里只负责画。 */
void oled_show_host(bool connected);

#ifdef __cplusplus
}
#endif
