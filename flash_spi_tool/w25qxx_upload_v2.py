#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
W25Qxx Flash 串口烧录工具 (v2)
通过串口将 .bin 文件分包发送给单片机，单片机接收后写入外部 W25Qxx Flash。
通信协议：帧校验 + 应答机制 + 超时重发，确保传输可靠可控。

v2 变更：
  - 数据长度字段改为 2 字节（大端），支持 4096 字节/帧
  - 每帧数据域固定 4096 字节，最后一帧不足则补 0x00
  - 新增初始化帧（CMD=0x03），携带烧写起始地址
  - 结束帧应答携带最终地址（4096 扇区对齐）

协议帧结构（统一格式）：
  [0xAA][CMD][数据长度2B(大端)][数据域N字节][校验和][0x55]

  初始化帧: [0xAA][0x03][0x00 0x04][起始地址4B(大端)][校验和][0x55]
  数据帧:   [0xAA][0x01][0x10 0x00][数据域4096字节][校验和][0x55]
  结束帧:   [0xAA][0x02][0x00 0x00][校验和][0x55]

  应答成功(初始化/数据): [0xAA][0x10][0x00 0x00][校验和][0x55]
  应答成功(结束):        [0xAA][0x10][0x00 0x04][最终地址4B(大端)][校验和][0x55]
  应答失败:              [0xAA][0x11][0x00 0x00][校验和][0x55]

依赖: pip install pyserial
"""

import serial
import serial.tools.list_ports
import struct
import sys
import os
import time
import tkinter as tk
from tkinter import filedialog

# ──────────────────────── 协议常量 ────────────────────────
FRAME_START = 0xAA          # 起始符
FRAME_END = 0x55            # 结束符
CMD_DATA = 0x01             # 数据帧命令字
CMD_END = 0x02              # 结束帧命令字
CMD_INIT = 0x03             # 初始化帧命令字（携带起始地址）
ACK_SUCCESS = 0x10          # 应答成功
ACK_FAIL = 0x11             # 应答失败
SECTOR_SIZE = 4096          # W25Qxx 扇区大小
FRAME_DATA_LEN = SECTOR_SIZE  # 每帧数据域固定 4096 字节
ACK_TIMEOUT = 15.0          # 应答超时时间（秒），4096字节写入较慢
MAX_RETRY = 3               # 最大重发次数
SERIAL_WRITE_CHUNK = 128    # 分块发送，避开部分 USB 串口/驱动 2KB 连续写入问题
SERIAL_PACE_MARGIN = 1.50   # 按波特率估算发送耗时后再留余量
SERIAL_MIN_CHUNK_DELAY = 0.002  # 每块发送后的最小短间隔（秒）


# ──────────────────── 串口扫描与选择 ──────────────────────
def list_serial_ports():
    """扫描并列出所有可用串口"""
    ports = serial.tools.list_ports.comports()
    if not ports:
        print("[错误] 未检测到任何串口，请检查 USB 转 TTL 模块连接。")
        sys.exit(1)
    print("\n可用串口列表：")
    print("-" * 60)
    for i, port in enumerate(ports, 1):
        print(f"  [{i}] {port.device}  —  {port.description}")
    print("-" * 60)
    return ports


def select_port(ports):
    """用户选择串口"""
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
    """用户输入波特率，默认 115200"""
    while True:
        val = input(f"请输入波特率 (直接回车默认 {default}): ").strip()
        if not val:
            return default
        try:
            baud = int(val)
            if baud > 0:
                return baud
            print("[错误] 波特率必须为正整数。")
        except ValueError:
            print("[错误] 请输入有效的数字。")


def input_start_address():
    """用户输入烧写起始地址，必须为 4096 的整数倍（扇区对齐）"""
    while True:
        val = input("请输入烧写起始地址 (十六进制，如 0x000000，直接回车默认 0x000000): ").strip()
        if not val:
            return 0x000000
        try:
            addr = int(val, 16)
            if addr % SECTOR_SIZE != 0:
                print(f"[错误] 起始地址必须为 {SECTOR_SIZE} 的整数倍（扇区对齐）。")
                print(f"  可选地址: 0x000000, 0x001000, 0x002000, ...")
                continue
            if addr < 0 or addr >= 0x800000:  # W25Q64 最大 8MB
                print("[错误] 地址超出 W25Q64 范围 (0x000000~0x7FFFFF)。")
                continue
            return addr
        except ValueError:
            print("[错误] 请输入有效的十六进制地址。")


def input_continue(default=True):
    """询问是否继续下一次烧录"""
    default_text = "Y/n" if default else "y/N"
    while True:
        val = input(f"\n是否继续烧录新的文件到其他地址? ({default_text}): ").strip().lower()
        if not val:
            return default
        if val in ("y", "yes"):
            return True
        if val in ("n", "no"):
            return False
        print("[错误] 请输入 y 或 n。")


# ──────────────────── 文件选择 ────────────────────────────
def select_bin_file():
    """通过文件对话框选择 .bin 文件，失败则回退到手动输入"""
    try:
        root = tk.Tk()
        root.withdraw()
        root.attributes('-topmost', True)
        file_path = filedialog.askopenfilename(
            parent=root,
            title="选择 .bin 文件",
            filetypes=[("BIN 文件", "*.bin"), ("所有文件", "*.*")]
        )
        root.destroy()
        if file_path:
            return file_path
    except Exception:
        pass

    while True:
        file_path = input("请输入 .bin 文件路径: ").strip()
        if file_path and os.path.isfile(file_path):
            return file_path
        print("[错误] 文件不存在，请重新输入。")


# ──────────────────── 校验和计算 ──────────────────────────
def calc_checksum(data: bytes) -> int:
    """
    计算校验和：所有字节累加和取低 8 位
    data: 从起始符到数据域的所有字节
    """
    return sum(data) & 0xFF


# ──────────────────── 帧组装 ──────────────────────────────
def build_init_frame(start_addr: int) -> bytes:
    """
    组装初始化帧，携带烧写起始地址
    格式: [0xAA][0x03][0x00 0x04][起始地址4B(大端)][校验和][0x55]
    """
    addr_bytes = struct.pack('>I', start_addr)  # 4字节大端
    len_bytes = struct.pack('>H', 4)             # 数据长度=4
    # 校验和范围：起始符 + 命令字 + 长度(2B) + 数据域
    checksum_input = bytes([FRAME_START, CMD_INIT]) + len_bytes + addr_bytes
    checksum = calc_checksum(checksum_input)
    frame = bytes([FRAME_START, CMD_INIT]) + len_bytes + addr_bytes + bytes([checksum, FRAME_END])
    return frame


def build_data_frame(payload: bytes) -> bytes:
    """
    组装数据帧，数据域固定 4096 字节（不足补零）
    格式: [0xAA][0x01][0x10 0x00][数据域4096字节][校验和][0x55]
    """
    # 不足 4096 字节则补零
    if len(payload) < FRAME_DATA_LEN:
        payload = payload + b'\x00' * (FRAME_DATA_LEN - len(payload))

    len_bytes = struct.pack('>H', FRAME_DATA_LEN)  # 0x1000
    # 校验和范围：起始符 + 命令字 + 长度(2B) + 数据域
    checksum_input = bytes([FRAME_START, CMD_DATA]) + len_bytes + payload
    checksum = calc_checksum(checksum_input)
    frame = bytes([FRAME_START, CMD_DATA]) + len_bytes + payload + bytes([checksum, FRAME_END])
    return frame


def build_end_frame() -> bytes:
    """
    组装结束帧
    格式: [0xAA][0x02][0x00 0x00][校验和][0x55]
    """
    len_bytes = struct.pack('>H', 0)
    checksum_input = bytes([FRAME_START, CMD_END]) + len_bytes
    checksum = calc_checksum(checksum_input)
    frame = bytes([FRAME_START, CMD_END]) + len_bytes + bytes([checksum, FRAME_END])
    return frame


def write_frame(ser: serial.Serial, frame: bytes, chunk_size: int = SERIAL_WRITE_CHUNK):
    """
    分块发送一帧。帧内容不变，只控制主机侧写入节奏。
    部分 Windows USB 串口驱动一次 write 大于 2KB 时会出现后半段延迟/丢失，
    MCU 侧表现为收到 2048 字节左右后等待超时。
    """
    baudrate = int(ser.baudrate or 115200)
    for offset in range(0, len(frame), chunk_size):
        chunk = frame[offset:offset + chunk_size]
        ser.write(chunk)
        ser.flush()
        physical_time = len(chunk) * 10.0 / baudrate
        time.sleep(max(SERIAL_MIN_CHUNK_DELAY, physical_time * SERIAL_PACE_MARGIN))


# ──────────────────── 应答接收与解析 ──────────────────────
def wait_for_ack(ser: serial.Serial, timeout: float = ACK_TIMEOUT):
    """
    等待单片机应答帧
    返回值:
      (ACK_SUCCESS, data_bytes)  — 应答成功，data_bytes 为应答数据域（结束帧含最终地址）
      (ACK_FAIL, None)           — 应答失败
      (-1, None)                 — 超时或格式错误

    应答帧格式: [0xAA][0x10/0x11][数据长度2B(大端)][数据域][校验和][0x55]
    """
    start_time = time.time()
    buf = bytearray()

    while (time.time() - start_time) < timeout:
        available = ser.in_waiting
        if available > 0:
            buf.extend(ser.read(available))

        # 尝试从缓冲区中找到完整应答帧
        while len(buf) >= 6:  # 最短帧：起始符+命令字+长度2B+校验和+结束符 = 6
            if buf[0] != FRAME_START:
                buf.pop(0)
                continue

            if len(buf) < 6:
                break

            ack_cmd = buf[1]
            if ack_cmd not in (ACK_SUCCESS, ACK_FAIL):
                buf.pop(0)
                continue

            # 读取 2 字节数据长度（大端）
            data_len = struct.unpack('>H', bytes(buf[2:4]))[0]
            # 应答帧总长度 = 1(起始) + 1(命令) + 2(长度) + data_len + 1(校验) + 1(结束)
            total_len = 6 + data_len

            if len(buf) < total_len:
                break  # 数据不足，继续等待

            # 提取完整应答帧
            frame = bytes(buf[:total_len])

            # 验证校验和
            checksum_range = frame[0:4 + data_len]  # 起始符~数据域
            expected_checksum = calc_checksum(checksum_range)
            actual_checksum = frame[4 + data_len]

            # 验证结束符
            actual_end = frame[5 + data_len]

            # 消费已解析字节
            del buf[:total_len]

            if actual_checksum != expected_checksum or actual_end != FRAME_END:
                continue

            # 提取数据域
            ack_data = frame[4:4 + data_len] if data_len > 0 else b''

            return (ack_cmd, ack_data)

        time.sleep(0.01)

    return (-1, None)  # 超时


# ──────────────────── 进度显示 ────────────────────────────
def show_progress(sent: int, total: int):
    """显示发送进度"""
    pct = sent / total * 100 if total > 0 else 0
    bar_len = 40
    filled = int(bar_len * sent / total) if total > 0 else 0
    bar = '█' * filled + '░' * (bar_len - filled)
    print(f"\r  进度: [{bar}] {pct:6.2f}%  ({sent}/{total} 字节)", end='', flush=True)


# ──────────────────── 主发送流程 ──────────────────────────
def send_bin_file(ser: serial.Serial, file_path: str, start_addr: int):
    """
    读取 .bin 文件并按协议分包发送
    """
    # 读取文件
    try:
        with open(file_path, 'rb') as f:
            file_data = f.read()
    except IOError as e:
        print(f"\n[错误] 文件读取错误: {e}")
        return False

    file_size = len(file_data)
    if file_size == 0:
        print("[错误] 文件为空，无需发送。")
        return False

    # 计算补零后的总大小（向上取整到 4096 的整数倍）
    padded_size = ((file_size + SECTOR_SIZE - 1) // SECTOR_SIZE) * SECTOR_SIZE
    total_frames = padded_size // SECTOR_SIZE

    print(f"\n文件大小:       {file_size} 字节 ({file_size / 1024:.2f} KB)")
    print(f"补零后大小:     {padded_size} 字节 ({padded_size / 1024:.2f} KB)")
    print(f"每帧数据域:     {FRAME_DATA_LEN} 字节 (1扇区)")
    print(f"烧写起始地址:   0x{start_addr:08X}")
    print(f"预计最终地址:   0x{start_addr + padded_size - 1:08X}")
    print(f"总帧数:         {total_frames} (数据帧) + 1 (初始化帧) + 1 (结束帧)")

    # 等待用户确认
    input("\n按回车键开始发送...")
    ser.reset_input_buffer()

    # ── 1. 发送初始化帧（携带起始地址） ──
    print("发送初始化帧...")
    init_frame = build_init_frame(start_addr)
    retry_count = 0
    while retry_count <= MAX_RETRY:
        try:
            write_frame(ser, init_frame)
        except serial.SerialException as e:
            print(f"\n[错误] 串口写入失败: {e}")
            return False

        ack_cmd, ack_data = wait_for_ack(ser)
        if ack_cmd == ACK_SUCCESS:
            print("初始化帧应答成功，单片机已准备就绪。")
            break
        elif ack_cmd == ACK_FAIL:
            code = ack_data[0] if ack_data else None
            detail = struct.unpack('>H', ack_data[1:3])[0] if ack_data and len(ack_data) >= 3 else None
            retry_count += 1
            if retry_count <= MAX_RETRY:
                print(f"[警告] 初始化帧应答失败 code={code:#04x}, detail={detail}，重发 ({retry_count}/{MAX_RETRY})...")
            else:
                print(f"[错误] 初始化帧重发 {MAX_RETRY} 次后仍失败，传输终止。")
                return False
        else:
            retry_count += 1
            if retry_count <= MAX_RETRY:
                print(f"[警告] 初始化帧应答超时，重发 ({retry_count}/{MAX_RETRY})...")
            else:
                print(f"[错误] 初始化帧重发 {MAX_RETRY} 次后仍超时，传输终止。")
                return False

    # ── 2. 循环发送数据帧 ──
    sent_bytes = 0
    frame_index = 0

    while sent_bytes < file_size:
        # 切分数据，每包 4096 字节，不足补零
        end = min(sent_bytes + FRAME_DATA_LEN, file_size)
        payload = file_data[sent_bytes:end]
        frame = build_data_frame(payload)  # 内部自动补零
        frame_index += 1

        # 发送当前帧（含重发机制）
        retry_count = 0
        while retry_count <= MAX_RETRY:
            try:
                write_frame(ser, frame)
            except serial.SerialException as e:
                print(f"\n[错误] 串口写入失败: {e}")
                return False

            ack_cmd, ack_data = wait_for_ack(ser)

            if ack_cmd == ACK_SUCCESS:
                sent_bytes = end
                show_progress(sent_bytes, file_size)
                break
            elif ack_cmd == ACK_FAIL:
                code = ack_data[0] if ack_data else None
                detail = struct.unpack('>H', ack_data[1:3])[0] if ack_data and len(ack_data) >= 3 else None
                retry_count += 1
                if retry_count <= MAX_RETRY:
                    print(f"\n[警告] 帧 {frame_index} 应答失败 code={code:#04x}, detail={detail}，重发 ({retry_count}/{MAX_RETRY})...")
                else:
                    print(f"\n[错误] 帧 {frame_index} 重发 {MAX_RETRY} 次后仍失败，传输终止。")
                    return False
            else:
                retry_count += 1
                if retry_count <= MAX_RETRY:
                    print(f"\n[警告] 帧 {frame_index} 应答超时，重发 ({retry_count}/{MAX_RETRY})...")
                else:
                    print(f"\n[错误] 帧 {frame_index} 重发 {MAX_RETRY} 次后仍超时，传输终止。")
                    return False

    # ── 3. 发送结束帧 ──
    print("\n\n发送结束帧...")
    end_frame = build_end_frame()
    retry_count = 0
    final_addr = None
    while retry_count <= MAX_RETRY:
        try:
            write_frame(ser, end_frame)
        except serial.SerialException as e:
            print(f"[错误] 串口写入失败: {e}")
            return False

        ack_cmd, ack_data = wait_for_ack(ser, timeout=15.0)  # 结束帧给更长超时
        if ack_cmd == ACK_SUCCESS:
            # 解析最终地址
            if len(ack_data) == 4:
                final_addr = struct.unpack('>I', ack_data)[0]
                print(f"结束帧应答成功，最终地址: 0x{final_addr:08X}")
            else:
                print("结束帧应答成功（未返回最终地址）。")
            return True
        elif ack_cmd == ACK_FAIL:
            code = ack_data[0] if ack_data else None
            detail = struct.unpack('>H', ack_data[1:3])[0] if ack_data and len(ack_data) >= 3 else None
            retry_count += 1
            if retry_count <= MAX_RETRY:
                print(f"[警告] 结束帧应答失败 code={code:#04x}, detail={detail}，重发 ({retry_count}/{MAX_RETRY})...")
            else:
                print(f"[错误] 结束帧重发 {MAX_RETRY} 次后仍失败，传输终止。")
                return False
        else:
            retry_count += 1
            if retry_count <= MAX_RETRY:
                print(f"[警告] 结束帧应答超时，重发 ({retry_count}/{MAX_RETRY})...")
            else:
                print(f"[错误] 结束帧重发 {MAX_RETRY} 次后仍超时，传输终止。")
                return False

    return False


# ──────────────────── 程序入口 ────────────────────────────
def main():
    print("=" * 60)
    print("       W25Qxx Flash 串口烧录工具 v2")
    print("       协议: 帧校验 + 应答 + 超时重发")
    print("       分包: 4096字节/帧 (扇区对齐)")
    print("=" * 60)

    # 1. 选择串口
    ports = list_serial_ports()
    port_name = select_port(ports)

    # 2. 配置波特率
    baudrate = input_baudrate()

    # 3. 打开串口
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
        print("请检查连接及串口是否被其他程序占用。")
        sys.exit(1)

    # 4. 可连续烧录多个文件，串口保持打开
    try:
        while True:
            start_addr = input_start_address()

            file_path = select_bin_file()
            if not file_path:
                print("[错误] 未选择文件。")
                continue
            print(f"已选择文件: {file_path}")

            success = send_bin_file(ser, file_path, start_addr)
            if success:
                print("\n" + "=" * 60)
                print("  ★ 传输成功！ ★")
                print("=" * 60)
            else:
                print("\n" + "=" * 60)
                print("  ✖ 传输失败！ ✖")
                print("=" * 60)

            if not input_continue(default=True):
                break
    except KeyboardInterrupt:
        print("\n\n[中断] 用户取消传输。")
    finally:
        ser.close()
        print("串口已关闭。")


if __name__ == '__main__':
    main()
