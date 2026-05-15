#ifndef __UART_FLASH_LOADER_H
#define __UART_FLASH_LOADER_H

#ifdef __cplusplus
extern "C" {
#endif

#include "wy32f1xxx_hal.h"

// 上位机通过UART烧录Flash固件开关，移植时只需调整该宏即可
#ifndef ENABLE_UART_FLASH_LOADER
#define ENABLE_UART_FLASH_LOADER  0
#endif

// ============================== UART Flash烧录协议 ==============================
#define UART_FLASH_FRAME_START    0xAAU      // 帧起始字节（同步头）
#define UART_FLASH_FRAME_END      0x55U      // 帧结束字节
#define UART_FLASH_CMD_DATA       0x01U      // 数据帧命令（写入扇区数据）
#define UART_FLASH_CMD_END        0x02U      // 结束帧命令（烧录完成）
#define UART_FLASH_CMD_INIT       0x03U      // 初始化帧命令（设置起始地址）
#define UART_FLASH_ACK_SUCCESS    0x10U      // 操作成功应答
#define UART_FLASH_ACK_FAIL       0x11U      // 操作失败应答
#define UART_FLASH_SIZE_BYTES     0x800000UL // W25Q64总大小（8MB）
#define UART_FLASH_RX_TIMEOUT_MS  5000U      // 等待帧起始字节超时时间
#define UART_FLASH_BYTE_TIMEOUT_MS 3000U     // 接收单字节超时时间

// UART Flash烧录错误码定义
#define UART_FLASH_FAIL_CMD_TIMEOUT 0xE1U     // 命令字节接收超时
#define UART_FLASH_FAIL_LEN_TIMEOUT 0xE2U     // 长度字节接收超时
#define UART_FLASH_FAIL_PAYLOAD_TIMEOUT 0xE3U // 数据载荷接收超时
#define UART_FLASH_FAIL_CHECKSUM_TIMEOUT 0xE4U // 校验和字节接收超时
#define UART_FLASH_FAIL_END_TIMEOUT 0xE5U     // 帧结束字节接收超时
#define UART_FLASH_FAIL_LEN_OVERFLOW 0xE6U    // 数据长度超过缓冲区大小
#define UART_FLASH_FAIL_CHECKSUM 0xE7U        // 校验和不匹配
#define UART_FLASH_FAIL_END_BYTE 0xE8U        // 帧结束字节错误
#define UART_FLASH_FAIL_INIT_PARAM 0xE9U      // 初始化参数错误
#define UART_FLASH_FAIL_DATA_PARAM 0xEAU      // 数据帧参数错误
#define UART_FLASH_FAIL_END_PARAM 0xEBU       // 结束帧参数错误
#define UART_FLASH_FAIL_UNKNOWN_CMD 0xECU     // 收到未知命令

void UartFlashLoader_Run(uint8_t *rx_buf, uint16_t rx_buf_len);
void UartFlashLoader_DisableRxIrqAndFlush(void);

#ifdef __cplusplus
}
#endif

#endif /* __UART_FLASH_LOADER_H */