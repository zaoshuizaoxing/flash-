#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
W25Qxx 下位机模拟器 (v2)
模拟单片机接收端行为：接收帧 -> 校验 -> 写入文件 -> 应答。
与 w25qxx_upload_v2.py 配合测试，协议一致。

v2 变更：
  - 数据长度字段 2 字节（大端），支持 4096 字节/帧
  - 支持初始化帧（CMD=0x03），解析起始地址
  - 结束帧应答携带最终地址（扇区对齐）

测试方法（单机）：
  1. 安装虚拟串口对（com0com / VSPD），创建 COM3 <-> COM4
  2. 终端1: python w25qxx_simulator_v2.py   -> 选择 COM3
  3. 终端2: python w25qxx_upload_v2.py       -> 选择 COM4

依赖: pip install pyserial
"""

import serial
import serial.tools.list_ports
import struct
import sys
import os
import time

# ──────────────────────── 协议常量 ────────────────────────
FRAME_START = 0xAA
FRAME_END = 0x55
CMD_DATA = 0x01
CMD_END = 0x02
CMD_INIT = 0x03
ACK_SUCCESS = 0x10
ACK_FAIL = 0x11
SECTOR_SIZE = 4096


# ──────────────────── 校验和计算 ──────────────────────────
def calc_checksum(data: bytes) -> int:
    """所有字节累加和取低 8 位"""
    return sum(data) & 0xFF


# ──────────────────── 应答帧组装 ──────────────────────────
def build_ack_frame(ack_cmd: int, ack_data: bytes = b'') -> bytes:
    """
    组装应答帧
    格式: [0xAA][0x10/0x11][数据长度2B(大端)][数据域][校验和][0x55]
    ack_data: 应答数据域（结束帧应答时携带最终地址4字节）
    """
    data_len = len(ack_data)
    len_bytes = struct.pack('>H', data_len)
    checksum_input = bytes([FRAME_START, ack_cmd]) + len_bytes + ack_data
    checksum = calc_checksum(checksum_input)
    return bytes([FRAME_START, ack_cmd]) + len_bytes + ack_data + bytes([checksum, FRAME_END])


# ──────────────────── 帧解析 ──────────────────────────────
def parse_frame(buf: bytearray):
    """
    从缓冲区中尝试解析一帧
    返回:
      (cmd, data, checksum_ok) -- 成功解析
      None -- 缓冲区中无完整帧
    """
    while len(buf) >= 6:  # 最短帧：起始+命令+长度2B+校验+结束 = 6
        # 查找起始符
        if buf[0] != FRAME_START:
            buf.pop(0)
            continue

        if len(buf) < 6:
            return None

        cmd = buf[1]
        # 合法命令字检查
        if cmd not in (CMD_DATA, CMD_END, CMD_INIT):
            buf.pop(0)
            continue

        # 读取 2 字节数据长度（大端）
        data_len = struct.unpack('>H', bytes(buf[2:4]))[0]

        # 帧总长度 = 1(起始) + 1(命令) + 2(长度) + data_len + 1(校验) + 1(结束)
        total_len = 6 + data_len

        if len(buf) < total_len:
            return None  # 数据不足，等待更多

        # 提取完整帧
        frame = bytes(buf[:total_len])

        # 验证结束符
        if frame[-1] != FRAME_END:
            buf.pop(0)
            continue

        # 验证校验和
        # 校验范围：起始符 + 命令字 + 长度(2B) + 数据域
        checksum_range = frame[0:4 + data_len]
        expected_checksum = calc_checksum(checksum_range)
        actual_checksum = frame[4 + data_len]

        # 提取数据域
        data = frame[4:4 + data_len]

        # 消费已解析的字节
        del buf[:total_len]

        if actual_checksum != expected_checksum:
            return (cmd, data, False)
        else:
            return (cmd, data, True)


# ──────────────────── 串口选择 ──────────────────────────────
def select_port():
    """扫描并列出所有可用串口，用户选择"""
    ports = serial.tools.list_ports.comports()
    if not ports:
        print("[错误] 未检测到任何串口。")
        sys.exit(1)
    print("\n可用串口列表：")
    print("-" * 60)
    for i, port in enumerate(ports, 1):
        print(f"  [{i}] {port.device}  -  {port.description}")
    print("-" * 60)

    while True:
        try:
            choice = input(f"请选择串口编号 (1~{len(ports)}): ").strip()
            idx = int(choice) - 1
            if 0 <= idx < len(ports):
                return ports[idx].device
            print(f"[错误] 请输入 1~{len(ports)} 之间的数字。")
        except ValueError:
            print("[错误] 请输入有效的数字。")


def input_baudrate(default=115200):
    """用户输入波特率"""
    val = input(f"请输入波特率 (直接回车默认 {default}): ").strip()
    if not val:
        return default
    try:
        return int(val)
    except ValueError:
        print(f"[警告] 输入无效，使用默认值 {default}")
        return default


# ──────────────────── 模拟写入 Flash ──────────────────────
class FlashSimulator:
    """模拟 W25Qxx Flash，将接收到的数据写入本地文件"""

    def __init__(self, output_path: str, start_addr: int = 0):
        self.output_path = output_path
        self.start_addr = start_addr
        self.write_addr = start_addr
        self.file = open(output_path, 'wb')

    def write(self, data: bytes):
        """模拟扇区写入"""
        self.file.write(data)
        self.write_addr += len(data)

    def close(self):
        self.file.close()

    @property
    def total_written(self):
        return self.write_addr - self.start_addr

    @property
    def final_addr(self):
        """最终地址 = 当前写入地址 - 1（最后一个已写入字节）"""
        if self.write_addr > self.start_addr:
            return self.write_addr - 1
        return self.start_addr


# ──────────────────── 主接收流程 ──────────────────────────
def run_simulator(ser: serial.Serial, output_path: str):
    """
    模拟下位机主循环：接收帧 -> 校验 -> 写入 -> 应答
    """
    flash = None
    buf = bytearray()
    total_frames = 0
    error_count = 0
    start_addr = 0

    print(f"\n模拟器就绪，等待接收数据...")
    print(f"接收数据将保存至: {output_path}")
    print("(等待上位机发送...)\n")

    try:
        while True:
            # 读取串口数据
            available = ser.in_waiting
            if available > 0:
                data = ser.read(available)
                buf.extend(data)

            # 尝试解析帧
            result = parse_frame(buf)
            if result is None:
                time.sleep(0.01)
                continue

            cmd, data, checksum_ok = result

            if cmd == CMD_INIT:
                # 初始化帧：解析起始地址
                if checksum_ok and len(data) == 4:
                    start_addr = struct.unpack('>I', data)[0]
                    flash = FlashSimulator(output_path, start_addr)
                    ack = build_ack_frame(ACK_SUCCESS)
                    ser.write(ack)
                    print(f"  [初始化帧] 起始地址: 0x{start_addr:08X} | 应答: 成功")
                else:
                    ack = build_ack_frame(ACK_FAIL)
                    ser.write(ack)
                    print(f"  [初始化帧] 校验错误或数据异常 | 应答: 失败")

            elif cmd == CMD_DATA:
                if flash is None:
                    # 未收到初始化帧，先创建默认
                    flash = FlashSimulator(output_path, 0)

                total_frames += 1
                if checksum_ok:
                    # 校验通过 -> 模拟写入 Flash -> 应答成功
                    flash.write(data)
                    ack = build_ack_frame(ACK_SUCCESS)
                    ser.write(ack)
                    print(f"  [帧 {total_frames:4d}] 数据 {len(data):5d} 字节 | "
                          f"写入地址 0x{flash.write_addr:08X} | "
                          f"已写入 {flash.total_written} 字节 | 应答: 成功")
                else:
                    error_count += 1
                    ack = build_ack_frame(ACK_FAIL)
                    ser.write(ack)
                    print(f"  [帧 {total_frames:4d}] 校验和错误 | 应答: 失败")

            elif cmd == CMD_END:
                if checksum_ok:
                    # 结束帧应答携带最终地址
                    if flash is not None:
                        final_addr = flash.final_addr
                        final_addr_bytes = struct.pack('>I', final_addr)
                        ack = build_ack_frame(ACK_SUCCESS, final_addr_bytes)
                        ser.write(ack)
                        print(f"\n  [结束帧] 收到传输结束命令 | 最终地址: 0x{final_addr:08X} | 应答: 成功")
                    else:
                        ack = build_ack_frame(ACK_SUCCESS)
                        ser.write(ack)
                        print(f"\n  [结束帧] 收到传输结束命令 | 应答: 成功")
                else:
                    ack = build_ack_frame(ACK_FAIL)
                    ser.write(ack)
                    print(f"\n  [结束帧] 校验和错误 | 应答: 失败")
                break

    except KeyboardInterrupt:
        print("\n\n[中断] 用户手动停止。")
    finally:
        if flash is not None:
            flash.close()
            print(f"\n接收统计：")
            print(f"  起始地址:   0x{start_addr:08X}")
            print(f"  最终地址:   0x{flash.final_addr:08X}")
            print(f"  总帧数:     {total_frames}")
            print(f"  校验错误:   {error_count}")
            print(f"  总写入字节: {flash.total_written}")
            print(f"  输出文件:   {flash.output_path}")


# ──────────────────── 程序入口 ────────────────────────────
def main():
    print("=" * 60)
    print("       W25Qxx 下位机模拟器 v2")
    print("       模拟单片机接收端 + Flash 写入")
    print("       分包: 4096字节/帧 (扇区对齐)")
    print("=" * 60)

    # 1. 选择串口
    port_name = select_port()

    # 2. 配置波特率
    baudrate = input_baudrate()

    # 3. 设置输出文件
    output_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "received_output.bin")
    print(f"\n接收文件默认保存至: {output_path}")
    custom = input("自定义输出路径 (直接回车使用默认): ").strip()
    if custom:
        output_path = custom

    # 4. 打开串口
    try:
        ser = serial.Serial(
            port=port_name,
            baudrate=baudrate,
            bytesize=serial.EIGHTBITS,
            parity=serial.PARITY_NONE,
            stopbits=serial.STOPBITS_ONE,
            timeout=0.1
        )
        print(f"\n串口已打开: {port_name} @ {baudrate} (8N1)")
    except serial.SerialException as e:
        print(f"\n[错误] 无法打开串口: {e}")
        sys.exit(1)

    # 5. 运行模拟器
    try:
        run_simulator(ser, output_path)
    finally:
        ser.close()
        print("串口已关闭。")


if __name__ == '__main__':
    main()
