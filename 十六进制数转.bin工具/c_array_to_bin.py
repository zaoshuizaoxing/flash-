"""
识别 .c 文件中的 const unsigned char 类型数组，
并将数组中的十六进制数据转换为 .bin 文件。
"""

import re
import sys
import os
import tkinter as tk
from tkinter import filedialog


def parse_c_array_to_bytes(c_file_path):
    """解析 .c 文件，提取所有 const unsigned char 数组的十六进制数据"""
    with open(c_file_path, 'r', encoding='utf-8') as f:
        content = f.read()

    # 匹配 const unsigned char 数组声明，支持多种格式：
    # const unsigned char name[size] = { ... };
    # const unsigned char name[] = { ... };
    # 数组名可能包含特殊字符如单引号
    pattern = r'const\s+unsigned\s+char\s+([^\[\s]+)\s*\[\s*(\d*)\s*\]\s*=\s*\{(.*?)\}\s*;'
    matches = re.findall(pattern, content, re.DOTALL)

    if not matches:
        print("未找到 const unsigned char 类型的数组")
        return []

    results = []
    for name, declared_size, data_str in matches:
        # 提取所有十六进制数 (支持 0x 和 0X 前缀, 1-2位十六进制)
        hex_values = re.findall(r'0[xX][0-9a-fA-F]{1,2}', data_str)

        byte_data = bytearray()
        for hv in hex_values:
            byte_data.append(int(hv, 16))

        declared_size_int = int(declared_size) if declared_size else len(byte_data)

        if declared_size and len(byte_data) != declared_size_int:
            print(f"警告: 数组 {name} 声明大小 {declared_size_int} 与实际数据量 {len(byte_data)} 不一致")

        results.append({
            'name': name,
            'declared_size': declared_size_int,
            'actual_size': len(byte_data),
            'data': bytes(byte_data)
        })

    return results


def write_bin(data, output_path):
    """将字节数据写入 .bin 文件"""
    with open(output_path, 'wb') as f:
        f.write(data)


def main():
    if len(sys.argv) < 2:
        # 无命令行参数时，弹出文件选择对话框
        root = tk.Tk()
        root.withdraw()
        c_file_path = filedialog.askopenfilename(
            title="选择 .c 文件",
            filetypes=[("C 文件", "*.c"), ("所有文件", "*.*")]
        )
        root.destroy()
        if not c_file_path:
            print("未选择文件，程序退出")
            input("按回车键退出...")
            sys.exit(0)
        output_dir = os.path.dirname(c_file_path) or '.'
    else:
        c_file_path = sys.argv[1]
        output_dir = sys.argv[2] if len(sys.argv) > 2 else os.path.dirname(c_file_path) or '.'

    if not os.path.isfile(c_file_path):
        print(f"错误: 文件 {c_file_path} 不存在")
        sys.exit(1)

    arrays = parse_c_array_to_bytes(c_file_path)

    if not arrays:
        print("没有可转换的数组")
        sys.exit(1)

    os.makedirs(output_dir, exist_ok=True)

    for arr in arrays:
        # 清理文件名中的特殊字符
        safe_name = re.sub(r'[^\w\-.]', '_', arr['name'])
        bin_name = safe_name + '.bin'
        bin_path = os.path.join(output_dir, bin_name)
        write_bin(arr['data'], bin_path)
        print(f"已转换: {arr['name']} ({arr['actual_size']} 字节) -> {bin_path}")


if __name__ == '__main__':
    try:
        main()
    except Exception as e:
        print(f"错误: {e}")
    input("按回车键退出...")
