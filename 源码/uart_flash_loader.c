#include "uart_flash_loader.h"
#include "w25qxx.h"

static uint8_t uart_flash_fail_code = 0U;
static uint16_t uart_flash_fail_detail = 0U;

static uint8_t uart_flash_rx_buf[W25QXX_SECTOR_SIZE];

/**
 * @brief  累加计算UART Flash烧录的校验和
 * @param  checksum: 当前校验和
 * @param  data: 待累加的数据字节
 * @retval 新的校验和
 */
static uint8_t UartFlashChecksumAdd(uint8_t checksum, uint8_t data)
{
    return (uint8_t)(checksum + data);
}
/**
 * @brief  通过UART发送一个字节（寄存器级操作）
 * @param  data: 待发送的数据字节
 */
static void UartFlashSendByte(uint8_t data)
{
    while (!(UART0->STA & UART_STA_TFEMPSTA)) {
        // 等待发送FIFO为空
    }
    UART0->TXFIFO = data; // 写入发送FIFO
}
/**
 * @brief  清除UART接收相关的中断标志
 */
static void UartFlashClearRxFlags(void)
{
    UART0->ICLR = UART_ICLR_RTOCLR | UART_ICLR_RFOVFCLR | UART_ICLR_PERRCLR | UART_ICLR_FERRCLR;
}
/**
 * @brief  带超时地从UART读取一个字节
 * @param  data: 指向存储读取数据的指针
 * @param  timeout_ms: 超时时间（毫秒）
 * @retval 1=成功读取，0=超时
 */
static uint8_t UartFlashReadByte(uint8_t *data, uint32_t timeout_ms)
{
    uint32_t start_tick = HAL_GetTick();

    while ((HAL_GetTick() - start_tick) < timeout_ms) {
        if (UART0->STA & UART_STA_RXNEMPSTA) {
            *data = (uint8_t)(UART0->RXFIFO & 0xFFU);
            UartFlashClearRxFlags();
            return 1U;
        }
        UartFlashClearRxFlags();
    }
    return 0U; // 超时
}

/**
 * @brief  禁用UART接收中断并清空接收缓冲区
 */
void UartFlashLoader_DisableRxIrqAndFlush(void)
{
    // 禁用UART0中断
    HAL_NVIC_DisableIRQ(UART0_IRQn);
    HAL_NVIC_ClearPendingIRQ(UART0_IRQn);
    UART0->IEN &= ~(UART_IEN_RXNEMPIE | UART_IEN_RTOIE | UART_IEN_RFOVFIE);

    // 清空接收FIFO
    while (UART0->STA & UART_STA_RXNEMPSTA) {
        (void)UART0->RXFIFO;
    }

    // 清除所有中断标志
    UART0->ICLR = UART_ICLR_RXNEMPCLR | UART_ICLR_RFTHCLR | UART_ICLR_RFULCLR
                | UART_ICLR_RTOCLR | UART_ICLR_RFOVFCLR | UART_ICLR_PERRCLR | UART_ICLR_FERRCLR;
}

/**
 * @brief  通过UART发送应答帧
 * @param  ack_cmd: 应答命令字
 * @param  data: 应答数据指针
 * @param  data_len: 应答数据长度
 */
static void UartFlashSendAck(uint8_t ack_cmd, const uint8_t *data, uint16_t data_len)
{
    uint16_t i;
    uint8_t checksum = 0U;
    uint8_t len_hi = (uint8_t)(data_len >> 8);
    uint8_t len_lo = (uint8_t)data_len;

    // 计算校验和
    checksum = UartFlashChecksumAdd(checksum, UART_FLASH_FRAME_START);
    checksum = UartFlashChecksumAdd(checksum, ack_cmd);
    checksum = UartFlashChecksumAdd(checksum, len_hi);
    checksum = UartFlashChecksumAdd(checksum, len_lo);

    // 发送帧头
    UartFlashSendByte(UART_FLASH_FRAME_START);
    UartFlashSendByte(ack_cmd);
    UartFlashSendByte(len_hi);
    UartFlashSendByte(len_lo);

    // 发送数据
    for (i = 0U; i < data_len; i++) {
        checksum = UartFlashChecksumAdd(checksum, data[i]);
        UartFlashSendByte(data[i]);
    }

    // 发送帧尾（校验和+结束字节）
    UartFlashSendByte(checksum);
    UartFlashSendByte(UART_FLASH_FRAME_END);
}

/**
 * @brief  发送成功应答
 */
static void UartFlashSendAckSuccess(void)
{
    UartFlashSendAck(UART_FLASH_ACK_SUCCESS, 0, 0U);
}

/**
 * @brief  发送失败应答（包含错误码和详情）
 */
static void UartFlashSendAckFail(void)
{
    uint8_t fail_data[3];

    fail_data[0] = uart_flash_fail_code;
    fail_data[1] = (uint8_t)(uart_flash_fail_detail >> 8);
    fail_data[2] = (uint8_t)uart_flash_fail_detail;
    UartFlashSendAck(UART_FLASH_ACK_FAIL, fail_data, 3U);
    uart_flash_fail_code = 0U;
    uart_flash_fail_detail = 0U;
}

/**
 * @brief  发送最终写入地址（成功应答）
 * @param  final_addr: 最终写入的Flash地址
 */
static void UartFlashSendFinalAddr(uint32_t final_addr)
{
    uint8_t data[4];

    data[0] = (uint8_t)(final_addr >> 24);
    data[1] = (uint8_t)(final_addr >> 16);
    data[2] = (uint8_t)(final_addr >> 8);
    data[3] = (uint8_t)final_addr;
    UartFlashSendAck(UART_FLASH_ACK_SUCCESS, data, 4U);
}

/**
 * @brief  带超时地读取一帧UART数据
 * @param  cmd: 指向存储命令字的指针
 * @param  payload: 指向存储数据载荷的缓冲区
 * @param  payload_size: 载荷缓冲区大小
 * @param  payload_len: 指向存储实际载荷长度的指针
 * @retval 0=等待起始字节超时，1=成功，2=接收过程中出错
 */
static uint8_t UartFlashReadFrame(uint8_t *cmd, uint8_t *payload, uint16_t payload_size, uint16_t *payload_len)
{
    uint8_t byte;
    uint8_t checksum;
    uint8_t recv_checksum;
    uint16_t data_len;
    uint16_t i;

    // 1. 等待帧起始字节
    do {
        if (!UartFlashReadByte(&byte, UART_FLASH_RX_TIMEOUT_MS)) {
            return 0U; // 超时
        }
    } while (byte != UART_FLASH_FRAME_START);

    checksum = UartFlashChecksumAdd(0U, byte);

    // 2. 读取命令字
    if (!UartFlashReadByte(cmd, UART_FLASH_BYTE_TIMEOUT_MS)) {
        uart_flash_fail_code = UART_FLASH_FAIL_CMD_TIMEOUT;
        return 2U;
    }
    checksum = UartFlashChecksumAdd(checksum, *cmd);

    // 3. 读取数据长度（大端）
    if (!UartFlashReadByte(&byte, UART_FLASH_BYTE_TIMEOUT_MS)) {
        uart_flash_fail_code = UART_FLASH_FAIL_LEN_TIMEOUT;
        return 2U;
    }
    checksum = UartFlashChecksumAdd(checksum, byte);
    data_len = ((uint16_t)byte) << 8;

    if (!UartFlashReadByte(&byte, UART_FLASH_BYTE_TIMEOUT_MS)) {
        uart_flash_fail_code = UART_FLASH_FAIL_LEN_TIMEOUT;
        return 2U;
    }
    checksum = UartFlashChecksumAdd(checksum, byte);
    data_len |= byte;

    // 4. 检查长度是否溢出
    if (data_len > payload_size) {
        uart_flash_fail_code = UART_FLASH_FAIL_LEN_OVERFLOW;
        uart_flash_fail_detail = data_len;
        // 丢弃剩余数据
        for (i = 0U; i < (uint16_t)(data_len + 2U); i++) {
            if (!UartFlashReadByte(&byte, UART_FLASH_BYTE_TIMEOUT_MS)) {
                return 2U;
            }
        }
        return 2U;
    }

    // 5. 读取数据载荷
    for (i = 0U; i < data_len; i++) {
        if (!UartFlashReadByte(&payload[i], UART_FLASH_BYTE_TIMEOUT_MS)) {
            uart_flash_fail_code = UART_FLASH_FAIL_PAYLOAD_TIMEOUT;
            uart_flash_fail_detail = i;
            return 2U;
        }
        checksum = UartFlashChecksumAdd(checksum, payload[i]);
    }

    // 6. 读取校验和
    if (!UartFlashReadByte(&recv_checksum, UART_FLASH_BYTE_TIMEOUT_MS)) {
        uart_flash_fail_code = UART_FLASH_FAIL_CHECKSUM_TIMEOUT;
        uart_flash_fail_detail = data_len;
        return 2U;
    }

    // 7. 读取帧结束字节
    if (!UartFlashReadByte(&byte, UART_FLASH_BYTE_TIMEOUT_MS)) {
        uart_flash_fail_code = UART_FLASH_FAIL_END_TIMEOUT;
        uart_flash_fail_detail = data_len;
        return 2U;
    }

    // 8. 校验和检查
    if (recv_checksum != checksum) {
        uart_flash_fail_code = UART_FLASH_FAIL_CHECKSUM;
        uart_flash_fail_detail = data_len;
        return 2U;
    }
    // 9. 帧结束字节检查
    if (byte != UART_FLASH_FRAME_END) {
        uart_flash_fail_code = UART_FLASH_FAIL_END_BYTE;
        uart_flash_fail_detail = byte;
        return 2U;
    }

    *payload_len = data_len;
    return 1U; // 成功
}

/**
 * @brief  从大端字节序加载32位整数
 * @param  data: 指向4字节数据的指针
 * @retval 32位整数
 */
static uint32_t UartFlashLoadBe32(const uint8_t *data)
{
    uint32_t value = 0U;

    value |= ((uint32_t)data[0]) << 24;
    value |= ((uint32_t)data[1]) << 16;
    value |= ((uint32_t)data[2]) << 8;
    value |= data[3];
    return value;
}

/**
 * @brief  UART Flash烧录器主循环
 */
void UartFlashLoader_Run(void)
{
    uint8_t cmd = 0U;
    uint16_t payload_len = 0U;
    uint32_t current_addr = 0U;
    uint8_t inited = 0U;
    uint8_t frame_state;
    uint8_t *rx_buf = uart_flash_rx_buf;
    uint16_t rx_buf_len = (uint16_t)W25QXX_SECTOR_SIZE;

    UartFlashLoader_DisableRxIrqAndFlush();

    while (1) {
        // 读取一帧数据
        frame_state = UartFlashReadFrame(&cmd, rx_buf, rx_buf_len, &payload_len);
        if (frame_state == 0U) {
            continue; // 等待起始字节超时，继续
        }
        if (frame_state != 1U) {
            UartFlashSendAckFail(); // 接收出错，发送失败应答
            continue;
        }

        // 处理命令
        if (cmd == UART_FLASH_CMD_INIT) {
            // 初始化命令：设置起始地址
            if (payload_len == 4U) {
                current_addr = UartFlashLoadBe32(rx_buf);
            }
            // 检查地址合法性（扇区对齐、在Flash范围内）
            if ((payload_len == 4U)
                && ((current_addr % W25QXX_SECTOR_SIZE) == 0U)
                && (current_addr < W25QXX_FLASH_SIZE_BYTES)) {
                inited = 1U;
                UartFlashSendAckSuccess();
            } else {
                inited = 0U;
                uart_flash_fail_code = UART_FLASH_FAIL_INIT_PARAM;
                UartFlashSendAckFail();
            }
        } else if (cmd == UART_FLASH_CMD_DATA) {
            // 数据命令：擦除扇区并写入数据
            if ((inited != 0U)
                && (payload_len == W25QXX_SECTOR_SIZE)
                && ((current_addr + W25QXX_SECTOR_SIZE) <= W25QXX_FLASH_SIZE_BYTES)) {
                W25QXX_Erase_Sector(current_addr / W25QXX_SECTOR_SIZE); // 擦除扇区
                W25QXX_Write_NoCheck(rx_buf, current_addr, W25QXX_SECTOR_SIZE); // 写入数据
                current_addr += W25QXX_SECTOR_SIZE; // 更新地址
                UartFlashSendAckSuccess();
            } else {
                uart_flash_fail_code = UART_FLASH_FAIL_DATA_PARAM;
                uart_flash_fail_detail = payload_len;
                UartFlashSendAckFail();
            }
        } else if (cmd == UART_FLASH_CMD_END) {
            // 结束命令：返回最终写入地址
            if ((inited != 0U) && (payload_len == 0U)) {
                UartFlashSendFinalAddr(current_addr);
            } else {
                uart_flash_fail_code = UART_FLASH_FAIL_END_PARAM;
                UartFlashSendAckFail();
            }
        } else {
            // 未知命令
            uart_flash_fail_code = UART_FLASH_FAIL_UNKNOWN_CMD;
            UartFlashSendAckFail();
        }
    }
}
