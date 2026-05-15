#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
通信协议自测试脚本 (v2)
测试 v2 协议：2字节数据长度、4096分包补零、初始化帧、最终地址返回。

运行: python test_protocol_v2.py
"""

import os
import sys
import struct
import random

from w25qxx_upload_v2 import (
    build_init_frame, build_data_frame, build_end_frame, calc_checksum,
    FRAME_START, FRAME_END, CMD_DATA, CMD_END, CMD_INIT,
    ACK_SUCCESS, ACK_FAIL, SECTOR_SIZE, FRAME_DATA_LEN
)

from w25qxx_simulator_v2 import parse_frame, build_ack_frame


passed = 0
failed = 0


def test(name, condition, detail=""):
    global passed, failed
    if condition:
        passed += 1
        print(f"  [PASS] {name}")
    else:
        failed += 1
        print(f"  [FAIL] {name}  {detail}")


# ──────────────────── 1. 校验和测试 ──────────────────────
def test_checksum():
    print("\n=== 校验和测试 ===")
    cs = calc_checksum(bytes([0xAA, 0x03, 0x00, 0x04, 0x00, 0x00, 0x00, 0x00]))
    expected = (0xAA + 0x03 + 0x00 + 0x04 + 0x00 + 0x00 + 0x00 + 0x00) & 0xFF
    test("初始化帧校验和(地址0)", cs == expected, f"期望 {expected:#04x}, 实际 {cs:#04x}")

    cs = calc_checksum(bytes([0xAA, 0x02, 0x00, 0x00]))
    expected = (0xAA + 0x02 + 0x00 + 0x00) & 0xFF
    test("结束帧校验和", cs == expected)


# ──────────────────── 2. 初始化帧测试 ──────────────────────
def test_init_frame():
    print("\n=== 初始化帧测试 ===")
    for addr in [0x000000, 0x001000, 0x008000, 0x7FF000]:
        frame = build_init_frame(addr)
        test(f"初始化帧长度(地址0x{addr:06X})", len(frame) == 10,
             f"期望 10, 实际 {len(frame)}")
        test(f"初始化帧起始符", frame[0] == FRAME_START)
        test(f"初始化帧命令字=0x03", frame[1] == CMD_INIT)
        # 数据长度=4 (大端)
        data_len = struct.unpack('>H', frame[2:4])[0]
        test(f"初始化帧数据长度=4", data_len == 4)
        # 起始地址
        parsed_addr = struct.unpack('>I', frame[4:8])[0]
        test(f"初始化帧地址解析(0x{addr:06X})", parsed_addr == addr,
             f"期望 0x{addr:06X}, 实际 0x{parsed_addr:06X}")
        test(f"初始化帧结束符", frame[-1] == FRAME_END)

        # 解析验证
        buf = bytearray(frame)
        result = parse_frame(buf)
        test(f"初始化帧解析非空(0x{addr:06X})", result is not None)
        if result:
            cmd, data, checksum_ok = result
            test(f"初始化帧解析命令字", cmd == CMD_INIT)
            test(f"初始化帧解析校验通过", checksum_ok)
            parsed = struct.unpack('>I', data)[0]
            test(f"初始化帧解析地址匹配", parsed == addr)


# ──────────────────── 3. 数据帧测试 (4096字节+补零) ──────────
def test_data_frame():
    print("\n=== 数据帧测试 (4096字节/帧 + 补零) ===")

    # 恰好 4096 字节
    payload = bytes(range(256)) * 16  # 4096 字节
    frame = build_data_frame(payload)
    test("4096字节数据帧长度", len(frame) == 4 + 4096 + 2,
         f"期望 {4 + 4096 + 2}, 实际 {len(frame)}")
    data_len = struct.unpack('>H', frame[2:4])[0]
    test("4096字节数据帧长度字段=0x1000", data_len == 4096,
         f"实际 {data_len}")

    buf = bytearray(frame)
    result = parse_frame(buf)
    if result:
        cmd, data, checksum_ok = result
        test("4096字节解析数据长度", len(data) == 4096)
        test("4096字节解析校验通过", checksum_ok)
        test("4096字节解析数据匹配", data == payload)

    # 不足 4096 字节，自动补零
    short_payload = bytes([0xDE, 0xAD, 0xBE, 0xEF])  # 4 字节
    frame = build_data_frame(short_payload)
    test("补零帧总长度=4102", len(frame) == 4 + 4096 + 2,
         f"实际 {len(frame)}")

    buf = bytearray(frame)
    result = parse_frame(buf)
    if result:
        cmd, data, checksum_ok = result
        test("补零帧数据长度=4096", len(data) == 4096)
        test("补零帧前4字节匹配", data[:4] == short_payload)
        test("补零帧剩余字节为0", data[4:] == b'\x00' * (4096 - 4))
        test("补零帧校验通过", checksum_ok)

    # 1 字节补零
    frame = build_data_frame(bytes([0x42]))
    buf = bytearray(frame)
    result = parse_frame(buf)
    if result:
        test("1字节补零帧", result[1][0] == 0x42 and result[1][4095] == 0x00 and result[2])


# ──────────────────── 4. 结束帧测试 ──────────────────────
def test_end_frame():
    print("\n=== 结束帧测试 ===")
    frame = build_end_frame()
    test("结束帧长度=6", len(frame) == 6, f"实际 {len(frame)}")
    test("起始符", frame[0] == FRAME_START)
    test("命令字=0x02", frame[1] == CMD_END)
    data_len = struct.unpack('>H', frame[2:4])[0]
    test("数据长度=0", data_len == 0)
    test("结束符", frame[-1] == FRAME_END)

    buf = bytearray(frame)
    result = parse_frame(buf)
    if result:
        test("结束帧解析命令字", result[0] == CMD_END)
        test("结束帧解析数据为空", result[1] == b'')
        test("结束帧解析校验通过", result[2])


# ──────────────────── 5. 应答帧测试 ──────────────────────
def test_ack_frame():
    print("\n=== 应答帧测试 ===")

    # 简单成功应答（无数据）
    ack = build_ack_frame(ACK_SUCCESS)
    test("成功应答(无数据)长度=6", len(ack) == 6)
    test("成功应答命令字=0x10", ack[1] == ACK_SUCCESS)
    data_len = struct.unpack('>H', ack[2:4])[0]
    test("成功应答数据长度=0", data_len == 0)

    # 成功应答（携带最终地址）
    final_addr = 0x001FFF
    addr_bytes = struct.pack('>I', final_addr)
    ack = build_ack_frame(ACK_SUCCESS, addr_bytes)
    test("成功应答(含地址)长度=10", len(ack) == 10)
    data_len = struct.unpack('>H', ack[2:4])[0]
    test("成功应答(含地址)数据长度=4", data_len == 4)
    parsed_addr = struct.unpack('>I', ack[4:8])[0]
    test("成功应答最终地址匹配", parsed_addr == final_addr,
         f"期望 0x{final_addr:08X}, 实际 0x{parsed_addr:08X}")
    test("成功应答结束符", ack[-1] == FRAME_END)

    # 失败应答
    ack = build_ack_frame(ACK_FAIL)
    test("失败应答命令字=0x11", ack[1] == ACK_FAIL)


# ──────────────────── 6. 校验和错误注入 ──────────────────────
def test_checksum_error():
    print("\n=== 校验和错误注入测试 ===")
    payload = bytes([0x01, 0x02, 0x03])
    frame = build_data_frame(payload)

    # 篡改校验和
    corrupted = bytearray(frame)
    # 找到校验和位置: 4 + data_len
    data_len = struct.unpack('>H', corrupted[2:4])[0]
    cs_pos = 4 + data_len
    corrupted[cs_pos] ^= 0xFF
    buf = bytearray(corrupted)
    result = parse_frame(buf)
    if result:
        test("篡改校验和 checksum_ok=False", result[2] is False)

    # 篡改数据域
    corrupted = bytearray(frame)
    corrupted[5] ^= 0x01
    buf = bytearray(corrupted)
    result = parse_frame(buf)
    if result:
        test("篡改数据域 checksum_ok=False", result[2] is False)


# ──────────────────── 7. 端到端传输测试 ──────────────────────
def test_e2e_transfer():
    """模拟完整传输：初始化帧 -> 数据帧(4096补零) -> 结束帧(含最终地址)"""
    print("\n=== 端到端传输测试 ===")

    start_addr = 0x001000  # 扇区1起始
    test_data = bytes(random.randint(0, 255) for _ in range(5000))  # 5000 字节
    total_size = len(test_data)
    padded_size = ((total_size + SECTOR_SIZE - 1) // SECTOR_SIZE) * SECTOR_SIZE
    expected_final_addr = start_addr + padded_size - 1

    received_data = bytearray()
    frame_count = 0

    # ── 发送初始化帧 ──
    init_frame = build_init_frame(start_addr)
    buf = bytearray(init_frame)
    result = parse_frame(buf)
    test("初始化帧解析成功", result is not None)
    if result:
        cmd, data, checksum_ok = result
        test("初始化帧校验通过", checksum_ok)
        parsed_addr = struct.unpack('>I', data)[0]
        test("初始化帧地址匹配", parsed_addr == start_addr)
        # 模拟下位机应答
        ack = build_ack_frame(ACK_SUCCESS)
        # v2应答帧: [AA][CMD][LEN_H][LEN_L][CHECKSUM][55]，校验和在 index 4
        test("初始化帧应答校验", ack[4] == calc_checksum(ack[0:4]))

    # ── 发送数据帧 ──
    sent_bytes = 0
    while sent_bytes < total_size:
        end = min(sent_bytes + FRAME_DATA_LEN, total_size)
        payload = test_data[sent_bytes:end]
        frame = build_data_frame(payload)
        frame_count += 1

        buf = bytearray(frame)
        result = parse_frame(buf)
        test(f"数据帧 #{frame_count} 解析成功", result is not None)
        if result is None:
            return

        cmd, data, checksum_ok = result
        test(f"数据帧 #{frame_count} 校验通过", checksum_ok)
        test(f"数据帧 #{frame_count} 数据长度=4096", len(data) == SECTOR_SIZE)

        if checksum_ok:
            ack = build_ack_frame(ACK_SUCCESS)
            test(f"数据帧 #{frame_count} 应答校验", ack[4] == calc_checksum(ack[0:4]))
            received_data.extend(data)
            sent_bytes = end

    # ── 发送结束帧 ──
    end_frame = build_end_frame()
    buf = bytearray(end_frame)
    result = parse_frame(buf)
    test("结束帧解析成功", result is not None)
    if result:
        cmd, data, checksum_ok = result
        test("结束帧校验通过", checksum_ok)

        # 模拟下位机返回最终地址
        final_addr = start_addr + len(received_data) - 1
        final_addr_bytes = struct.pack('>I', final_addr)
        ack = build_ack_frame(ACK_SUCCESS, final_addr_bytes)
        test("结束帧应答含最终地址", len(ack) == 10)

        parsed_final = struct.unpack('>I', ack[4:8])[0]
        test(f"最终地址匹配 0x{expected_final_addr:08X}", parsed_final == expected_final_addr,
             f"期望 0x{expected_final_addr:08X}, 实际 0x{parsed_final:08X}")

    # ── 验证数据完整性（含补零部分）──
    test("接收数据长度=补零后大小", len(received_data) == padded_size,
         f"期望 {padded_size}, 实际 {len(received_data)}")
    test("原始数据部分匹配", received_data[:total_size] == test_data)
    test("补零部分全为0", received_data[total_size:] == b'\x00' * (padded_size - total_size))


# ──────────────────── 8. 重发场景测试 ──────────────────────
def test_retry_scenario():
    print("\n=== 重发场景测试 ===")
    payload = bytes([0xDE, 0xAD, 0xBE, 0xEF])
    frame = build_data_frame(payload)

    # 第1次：篡改校验和，模拟失败
    corrupted = bytearray(frame)
    data_len = struct.unpack('>H', corrupted[2:4])[0]
    cs_pos = 4 + data_len
    corrupted[cs_pos] ^= 0xFF
    buf = bytearray(corrupted)
    result = parse_frame(buf)
    if result:
        test("第1次发送校验失败", result[2] is False)
        ack = build_ack_frame(ACK_FAIL)
        test("下位机回复失败应答", ack[1] == ACK_FAIL)

    # 第2次：发送正确帧
    buf = bytearray(frame)
    result = parse_frame(buf)
    if result:
        test("第2次发送（重发）校验通过", result[2] is True)
        ack = build_ack_frame(ACK_SUCCESS)
        test("下位机回复成功应答", ack[1] == ACK_SUCCESS)


# ──────────────────── 主入口 ──────────────────────────────
def main():
    print("=" * 60)
    print("       W25Qxx 通信协议自测试 v2")
    print("=" * 60)

    test_checksum()
    test_init_frame()
    test_data_frame()
    test_end_frame()
    test_ack_frame()
    test_checksum_error()
    test_e2e_transfer()
    test_retry_scenario()

    print("\n" + "=" * 60)
    total = passed + failed
    print(f"  测试结果: {passed}/{total} 通过, {failed} 失败")
    if failed == 0:
        print("  ★ 全部通过 ★")
    else:
        print("  !! 存在失败 !!")
    print("=" * 60)

    sys.exit(0 if failed == 0 else 1)


if __name__ == '__main__':
    main()
