/**
 * @file    w25qxx.c
 * @brief   W25QXX SPI Flash driver for WY32F1030 (USI0 SPI Master)
 *
 * 基于 HAL_USI_SPI 驱动接口重构，适配 W25Q64
 * CS 引脚: PA12 (GPIO 软件控制)
 * SPI: USI0 (PA9=SCK, PB2=MOSI, PB1=MISO)
 */

#include "w25qxx.h"

extern USI_SPI_HandleTypeDef hspi0;

uint16_t W25QXX_TYPE = 0;  /* W25QXX_TYPE 在 main.c 中定义并初始化 */

/**
 * DMA 读 Flash 时 TX 端只需发送 0xFF (dummy clock)，
 * 使用固定源地址模式让 DMA 反复读取同一字节，节省 2047 字节 SRAM。
 */
static const uint8_t W25QXX_DMA_DUMMY_BYTE = 0xFFU;

#if W25QXX_ENABLE_CHECKED_WRITE
/* W25QXX_Write() 扇区缓冲区，注意: 占用 4KB SRAM (MCU 仅 8KB) */
static uint8_t W25QXX_BUFFER[W25QXX_SECTOR_SIZE];
#endif

/* ========================================================================== */
/*  SPI 底层收发函数                                                           */
/* ========================================================================== */

/**
 * @brief  SPI 单字节全双工收发
 * @param  txData  发送的字节
 * @retval 接收到的字节
 */
static uint8_t W25QXX_SPI_ReadWriteByte(uint8_t txData)
{
    uint8_t rxData;
    HAL_USI_SPI_TransmitReceive(&hspi0, &txData, &rxData, 1, 100);
    return rxData;
}

/**
 * @brief  微秒级延时 (近似值，基于 64MHz HRC)
 * @param  us  延时微秒数
 */
static void W25QXX_DelayUs(uint32_t us)
{
    /* 64MHz 下，每 us 约 64 个周期，每次循环约 4 条指令 => 约 16 iterations/us */
    volatile uint32_t count = us * 16;
    while (count--) {
        __NOP();
    }
}

/* ========================================================================== */
/*  W25QXX 驱动函数                                                            */
/* ========================================================================== */

/**
 * @brief  初始化 W25QXX，读取芯片 ID 并更新 W25QXX_TYPE
 */
void W25QXX_Init(void)
{
    W25QXX_CS_HIGH();
}

/**
 * @brief  读取状态寄存器1
 * @retval 状态寄存器值 (BIT0=BUSY)
 */
uint8_t W25QXX_ReadSR(void)
{
    uint8_t byte = 0;
    W25QXX_CS_LOW();
    W25QXX_SPI_ReadWriteByte(W25X_ReadStatusReg1);
    byte = W25QXX_SPI_ReadWriteByte(0xFF);
    W25QXX_CS_HIGH();
    return byte;
}

/**
 * @brief  写状态寄存器1
 * @param  sr  要写入的值 (仅 bit7,5,4,3,2 可写)
 */
void W25QXX_Write_SR(uint8_t sr)
{
    W25QXX_CS_LOW();
    W25QXX_SPI_ReadWriteByte(W25X_WriteStatusReg1);
    W25QXX_SPI_ReadWriteByte(sr);
    W25QXX_CS_HIGH();
}

/**
 * @brief  写使能 (将 WEL 置位)
 */
void W25QXX_Write_Enable(void)
{
    W25QXX_CS_LOW();
    W25QXX_SPI_ReadWriteByte(W25X_WriteEnable);
    W25QXX_CS_HIGH();
}

/**
 * @brief  写禁止 (将 WEL 清零)
 */
void W25QXX_Write_Disable(void)
{
    W25QXX_CS_LOW();
    W25QXX_SPI_ReadWriteByte(W25X_WriteDisable);
    W25QXX_CS_HIGH();
}

/**
 * @brief  读取 Manufacturer + Device ID (命令 0x90)
 * @retval 16-bit ID:
 *         0xEF13 = W25Q80, 0xEF14 = W25Q16, 0xEF15 = W25Q32,
 *         0xEF16 = W25Q64, 0xEF17 = W25Q128
 */
uint16_t W25QXX_ReadID(void)
{
    uint16_t id = 0;
    W25QXX_CS_LOW();
    W25QXX_SPI_ReadWriteByte(W25X_ManufactDeviceID);  /* 0x90 */
    W25QXX_SPI_ReadWriteByte(0x00);
    W25QXX_SPI_ReadWriteByte(0x00);
    W25QXX_SPI_ReadWriteByte(0x00);
    id  = W25QXX_SPI_ReadWriteByte(0xFF) << 8;  /* Manufacturer ID */
    id |= W25QXX_SPI_ReadWriteByte(0xFF);        /* Device ID */
    W25QXX_CS_HIGH();
    return id;
}

/**
 * @brief  读取 JEDEC ID (命令 0x9F)
 * @retval 24-bit JEDEC ID: [Manufacturer, MemoryType, Capacity]
 *         W25Q64 = 0xEF4017
 */
uint32_t W25QXX_ReadJEDECID(void)
{
    uint32_t id = 0;
    uint8_t txBuf[4] = {W25X_JedecDeviceID, 0xFF, 0xFF, 0xFF};
    uint8_t rxBuf[4];

    W25QXX_CS_LOW();
    HAL_USI_SPI_TransmitReceive(&hspi0, txBuf, rxBuf, 4, 100);
    W25QXX_CS_HIGH();

    id  = rxBuf[1] << 16;  /* Manufacturer ID */
    id |= rxBuf[2] << 8;   /* Memory Type */
    id |= rxBuf[3];         /* Capacity */
    return id;
}

/**
 * @brief  读取 SPI Flash 数据
 * @param  pBuffer       数据存储区
 * @param  ReadAddr      起始地址 (24-bit)
 * @param  NumByteToRead 读取字节数 (最大 65535)
 */
void W25QXX_Read(uint8_t *pBuffer, uint32_t ReadAddr, uint16_t NumByteToRead)
{
    uint8_t cmd[5];
    uint8_t dummy[32];
    uint16_t i;

    cmd[0] = W25X_FastReadData;
    cmd[1] = (uint8_t)(ReadAddr >> 16);
    cmd[2] = (uint8_t)(ReadAddr >> 8);
    cmd[3] = (uint8_t)(ReadAddr);
    cmd[4] = 0xFFU;

    for (i = 0; i < sizeof(dummy); i++) {
        dummy[i] = 0xFF;
    }

    W25QXX_CS_LOW();
    HAL_USI_SPI_Transmit(&hspi0, cmd, 5, 100);
    while (NumByteToRead > 0U) {
        uint16_t chunk = NumByteToRead;

        if (chunk > sizeof(dummy)) {
            chunk = sizeof(dummy);
        }
        HAL_USI_SPI_TransmitReceive(&hspi0, dummy, pBuffer, chunk, 100);
        pBuffer += chunk;
        NumByteToRead -= chunk;
    }
    W25QXX_CS_HIGH();
}

HAL_StatusTypeDef W25QXX_Read_DMA_Start(uint8_t *pBuffer, uint32_t ReadAddr, uint16_t NumByteToRead)
{
    uint8_t cmd[5];
    HAL_StatusTypeDef status;

    if ((pBuffer == 0) || (NumByteToRead == 0U)) {
        return HAL_ERROR;
    }

    cmd[0] = W25X_FastReadData;
    cmd[1] = (uint8_t)(ReadAddr >> 16);
    cmd[2] = (uint8_t)(ReadAddr >> 8);
    cmd[3] = (uint8_t)ReadAddr;
    cmd[4] = 0xFFU;

    W25QXX_CS_LOW();
    status = HAL_USI_SPI_Transmit(&hspi0, cmd, 5U, 100U);
    if (status != HAL_OK) {
        W25QXX_CS_HIGH();
        return status;
    }

    /* 将 TX DMA 源地址递增模式临时切换为 FIXED，
     * 使 DMA 反复从 W25QXX_DMA_DUMMY_BYTE 读取 0xFF，
     * 代替原来的 2048 字节 0xFF 缓冲区，节省 SRAM */
    hspi0.hdmatx->Instance->CNCON = (hspi0.hdmatx->Instance->CNCON & ~DMA_CNCON_SINC)
                                  | DMA_SINC_ADDR_FIXED;
    hspi0.hdmatx->Init.SrcInc = DMA_SINC_ADDR_FIXED;

    status = HAL_USI_SPI_TransmitReceive_DMA(&hspi0, (uint8_t *)&W25QXX_DMA_DUMMY_BYTE, pBuffer, NumByteToRead);
    if (status != HAL_OK) {
        W25QXX_CS_HIGH();
        /* 恢复 TX DMA 源地址递增模式 */
        hspi0.hdmatx->Instance->CNCON = (hspi0.hdmatx->Instance->CNCON & ~DMA_CNCON_SINC)
                                      | DMA_SINC_ADDR_AUTOINC;
        hspi0.hdmatx->Init.SrcInc = DMA_SINC_ADDR_AUTOINC;
    }
    return status;
}

void W25QXX_Read_DMA_End(void)
{
    /* 恢复 TX DMA 源地址递增模式 (其他 DMA TX 操作可能需要) */
    hspi0.hdmatx->Instance->CNCON = (hspi0.hdmatx->Instance->CNCON & ~DMA_CNCON_SINC)
                                  | DMA_SINC_ADDR_AUTOINC;
    hspi0.hdmatx->Init.SrcInc = DMA_SINC_ADDR_AUTOINC;

    W25QXX_CS_HIGH();
}

/**
 * @brief  SPI 在一页内写入少于 256 字节的数据
 * @param  pBuffer        数据存储区
 * @param  WriteAddr      起始地址 (24-bit)
 * @param  NumByteToWrite 写入字节数 (最大 256，不应跨页)
 */
void W25QXX_Write_Page(uint8_t *pBuffer, uint32_t WriteAddr, uint16_t NumByteToWrite)
{
    uint8_t cmd[4];
    cmd[0] = W25X_PageProgram;
    cmd[1] = (uint8_t)(WriteAddr >> 16);
    cmd[2] = (uint8_t)(WriteAddr >> 8);
    cmd[3] = (uint8_t)(WriteAddr);

    W25QXX_Write_Enable();
    W25QXX_CS_LOW();
    HAL_USI_SPI_Transmit(&hspi0, cmd, 4, 100);
    HAL_USI_SPI_Transmit(&hspi0, pBuffer, NumByteToWrite, 100);
    W25QXX_CS_HIGH();
    W25QXX_Wait_Busy();
}

/**
 * @brief  无校验写 SPI Flash (自动换页)
 *         必须确保所写地址范围内的数据全为 0xFF，否则非 0xFF 处写入失败！
 * @param  pBuffer        数据存储区
 * @param  WriteAddr      起始地址 (24-bit)
 * @param  NumByteToWrite 写入字节数 (最大 65535)
 */
void W25QXX_Write_NoCheck(uint8_t *pBuffer, uint32_t WriteAddr, uint16_t NumByteToWrite)
{
    uint16_t pageremain;

    if (NumByteToWrite == 0)
        return;
    pageremain = W25QXX_PAGE_SIZE - WriteAddr % W25QXX_PAGE_SIZE;

    if (NumByteToWrite <= pageremain)
        pageremain = NumByteToWrite;

    while (1) {
        W25QXX_Write_Page(pBuffer, WriteAddr, pageremain);
        if (NumByteToWrite == pageremain)
            break;
        pBuffer += pageremain;
        WriteAddr += pageremain;
        NumByteToWrite -= pageremain;
        if (NumByteToWrite > W25QXX_PAGE_SIZE)
            pageremain = W25QXX_PAGE_SIZE;
        else
            pageremain = NumByteToWrite;
    }
}

/**
 * @brief  写 SPI Flash (带擦除操作)
 *         在指定地址开始写入指定长度的数据，自动处理扇区擦除
 * @param  pBuffer        数据存储区
 * @param  WriteAddr      起始地址 (24-bit)
 * @param  NumByteToWrite 写入字节数 (最大 65535)
 */
#if W25QXX_ENABLE_CHECKED_WRITE
void W25QXX_Write(uint8_t *pBuffer, uint32_t WriteAddr, uint16_t NumByteToWrite)
{
    uint32_t secpos;
    uint16_t secoff;
    uint16_t secremain;
    uint16_t i;

    secpos    = WriteAddr / W25QXX_SECTOR_SIZE;   /* 扇区地址 */
    secoff    = WriteAddr % W25QXX_SECTOR_SIZE;   /* 扇区内偏移 */
    secremain = W25QXX_SECTOR_SIZE - secoff;      /* 扇区剩余空间 */

    if (NumByteToWrite <= secremain)
        secremain = NumByteToWrite;

    while (1) {
        W25QXX_Read(W25QXX_BUFFER, secpos * W25QXX_SECTOR_SIZE, W25QXX_SECTOR_SIZE);

        for (i = 0; i < secremain; i++) {
            if (W25QXX_BUFFER[secoff + i] != 0xFF)
                break;  /* 需要擦除 */
        }

        if (i < secremain) {
            W25QXX_Erase_Sector(secpos);
            for (i = 0; i < secremain; i++) {
                W25QXX_BUFFER[secoff + i] = pBuffer[i];
            }
            W25QXX_Write_NoCheck(W25QXX_BUFFER, secpos * W25QXX_SECTOR_SIZE, W25QXX_SECTOR_SIZE);
        } else {
            W25QXX_Write_NoCheck(pBuffer, WriteAddr, secremain);
        }

        if (NumByteToWrite == secremain)
            break;

        secpos++;
        secoff = 0;
        pBuffer += secremain;
        WriteAddr += secremain;
        NumByteToWrite -= secremain;
        if (NumByteToWrite > W25QXX_SECTOR_SIZE)
            secremain = W25QXX_SECTOR_SIZE;
        else
            secremain = NumByteToWrite;
    }
}

/**
 * @brief  擦除整个芯片 (等待时间超长)
 */
#endif

void W25QXX_Erase_Chip(void)
{
    W25QXX_Write_Enable();
    W25QXX_Wait_Busy();
    W25QXX_CS_LOW();
    W25QXX_SPI_ReadWriteByte(W25X_ChipErase);
    W25QXX_CS_HIGH();
    W25QXX_Wait_Busy();
}

/**
 * @brief  擦除一个扇区 (4KB)
 * @param  Dst_Addr  扇区编号 (0, 1, 2, ...)，内部会乘以 4096
 */
void W25QXX_Erase_Sector(uint32_t Dst_Addr)
{
    uint32_t addr = Dst_Addr * W25QXX_SECTOR_SIZE;
    uint8_t cmd[4];
    cmd[0] = W25X_SectorErase;
    cmd[1] = (uint8_t)(addr >> 16);
    cmd[2] = (uint8_t)(addr >> 8);
    cmd[3] = (uint8_t)(addr);

    W25QXX_Write_Enable();
    W25QXX_Wait_Busy();
    W25QXX_CS_LOW();
    HAL_USI_SPI_Transmit(&hspi0, cmd, 4, 100);
    W25QXX_CS_HIGH();
    W25QXX_Wait_Busy();
}

/**
 * @brief  等待 Flash 空闲 (轮询 BUSY 位)
 */
void W25QXX_Wait_Busy(void)
{
    while ((W25QXX_ReadSR() & 0x01) == 0x01)
        ;
}

/**
 * @brief  进入掉电模式
 */
void W25QXX_PowerDown(void)
{
    W25QXX_CS_LOW();
    W25QXX_SPI_ReadWriteByte(W25X_PowerDown);
    W25QXX_CS_HIGH();
    W25QXX_DelayUs(3);  /* tDP >= 3us */
}

/**
 * @brief  唤醒 (从掉电模式恢复)
 */
void W25QXX_WAKEUP(void)
{
    W25QXX_CS_LOW();
    W25QXX_SPI_ReadWriteByte(W25X_ReleasePowerDown);
    W25QXX_CS_HIGH();
    W25QXX_DelayUs(3);  /* tRES1 >= 3us */
}
