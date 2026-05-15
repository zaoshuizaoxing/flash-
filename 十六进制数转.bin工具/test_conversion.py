"""
测试脚本：验证 c_array_to_bin.py 的转换是否正确。
测试方法：
1. 用脚本将 .c 文件转换为 .bin 文件
2. 手动从 .c 文件中提取十六进制数据，与 .bin 文件内容逐字节比对
3. 同时测试多个边界情况
"""

import os
import sys
import re
import tempfile
import shutil

# 将脚本所在目录加入路径
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from c_array_to_bin import parse_c_array_to_bytes, write_bin


def hex_values_from_c_manual(c_file_path):
    """手动从 .c 文件提取十六进制数据（独立实现，用于交叉验证）"""
    with open(c_file_path, 'r', encoding='utf-8') as f:
        content = f.read()

    # 直接用正则提取所有 0x/0X 开头的十六进制数
    hex_values = re.findall(r'0[xX][0-9a-fA-F]{1,2}', content)
    return bytes(int(hv, 16) for hv in hex_values)


def test_with_real_file():
    """使用实际的 .c 文件进行测试"""
    # 查找实际存在的测试 .c 文件
    script_dir = os.path.dirname(os.path.abspath(__file__))
    c_file = None
    for fname in os.listdir(script_dir):
        if fname.endswith('.c') and fname.startswith('test'):
            c_file = os.path.join(script_dir, fname)
            break
    if c_file is None:
        c_file = os.path.join(script_dir, "test'.c")  # fallback

    if not os.path.exists(c_file):
        print(f"跳过实际文件测试: {c_file} 不存在")
        return

    # 方法1: 通过主脚本解析
    arrays = parse_c_array_to_bytes(c_file)
    assert len(arrays) > 0, "应至少识别到一个数组"

    script_data = arrays[0]['data']

    # 方法2: 手动提取
    manual_data = hex_values_from_c_manual(c_file)

    # 比对
    assert len(script_data) == len(manual_data), \
        f"数据长度不一致: 脚本={len(script_data)}, 手动={len(manual_data)}"

    for i in range(len(script_data)):
        assert script_data[i] == manual_data[i], \
            f"字节 {i} 不一致: 脚本=0x{script_data[i]:02X}, 手动=0x{manual_data[i]:02X}"

    # 写入 bin 并读回验证
    with tempfile.TemporaryDirectory() as tmpdir:
        bin_path = os.path.join(tmpdir, arrays[0]['name'] + '.bin')
        write_bin(arrays[0]['data'], bin_path)

        with open(bin_path, 'rb') as f:
            bin_data = f.read()

        assert bin_data == script_data, "写入 bin 文件后读回的数据与原始数据不一致"

    print(f"  实际文件测试通过: 数组 '{arrays[0]['name']}', {len(script_data)} 字节全部匹配")


def test_with_synthetic_data():
    """使用合成的测试数据进行边界测试"""
    tmpdir = tempfile.mkdtemp()
    try:
        # 测试1: 基本数组
        c1 = os.path.join(tmpdir, "test1.c")
        with open(c1, 'w') as f:
            f.write('const unsigned char data1[4] = { 0x01, 0x02, 0x03, 0x04 };\n')
        arrays = parse_c_array_to_bytes(c1)
        assert len(arrays) == 1
        assert arrays[0]['name'] == 'data1'
        assert arrays[0]['data'] == b'\x01\x02\x03\x04'
        assert arrays[0]['declared_size'] == 4
        assert arrays[0]['actual_size'] == 4
        print("  测试1 通过: 基本数组解析")

        # 测试2: 大写 0X 前缀 + 不规则空格
        c2 = os.path.join(tmpdir, "test2.c")
        with open(c2, 'w') as f:
            f.write('const unsigned char data2[6] = {\n0XFF,  0X00,0XAA,\n 0X55,  0XCC,0XDD\n};\n')
        arrays = parse_c_array_to_bytes(c2)
        assert len(arrays) == 1
        assert arrays[0]['data'] == b'\xFF\x00\xAA\x55\xCC\xDD'
        print("  测试2 通过: 大写 0X 前缀 + 不规则空格")

        # 测试3: 多个数组
        c3 = os.path.join(tmpdir, "test3.c")
        with open(c3, 'w') as f:
            f.write('const unsigned char arr_a[3] = { 0x10, 0x20, 0x30 };\n')
            f.write('const unsigned char arr_b[2] = { 0xAB, 0xCD };\n')
        arrays = parse_c_array_to_bytes(c3)
        assert len(arrays) == 2
        assert arrays[0]['name'] == 'arr_a'
        assert arrays[0]['data'] == b'\x10\x20\x30'
        assert arrays[1]['name'] == 'arr_b'
        assert arrays[1]['data'] == b'\xAB\xCD'
        print("  测试3 通过: 多数组解析")

        # 测试4: 无声明大小
        c4 = os.path.join(tmpdir, "test4.c")
        with open(c4, 'w') as f:
            f.write('const unsigned char nosize[] = { 0xEE, 0xFF };\n')
        arrays = parse_c_array_to_bytes(c4)
        assert len(arrays) == 1
        assert arrays[0]['data'] == b'\xEE\xFF'
        print("  测试4 通过: 无声明大小数组")

        # 测试5: 无匹配数组
        c5 = os.path.join(tmpdir, "test5.c")
        with open(c5, 'w') as f:
            f.write('int main() { return 0; }\n')
        arrays = parse_c_array_to_bytes(c5)
        assert len(arrays) == 0
        print("  测试5 通过: 无匹配数组返回空")

        # 测试6: bin 文件写入与读回
        c6 = os.path.join(tmpdir, "test6.c")
        with open(c6, 'w') as f:
            f.write('const unsigned char bindata[8] = { 0x00, 0x01, 0x7F, 0x80, 0xFF, 0xFE, 0xA5, 0x5A };\n')
        arrays = parse_c_array_to_bytes(c6)
        bin_path = os.path.join(tmpdir, "bindata.bin")
        write_bin(arrays[0]['data'], bin_path)
        with open(bin_path, 'rb') as f:
            bin_content = f.read()
        assert bin_content == b'\x00\x01\x7F\x80\xFF\xFE\xA5\x5A'
        assert os.path.getsize(bin_path) == 8
        print("  测试6 通过: bin 文件写入与读回验证")

    finally:
        shutil.rmtree(tmpdir)


def main():
    print("=" * 50)
    print("c_array_to_bin 转换测试")
    print("=" * 50)

    print("\n[1] 合成数据测试:")
    test_with_synthetic_data()

    print("\n[2] 实际文件测试:")
    test_with_real_file()

    print("\n" + "=" * 50)
    print("所有测试通过!")
    print("=" * 50)


if __name__ == '__main__':
    try:
        main()
    except Exception as e:
        print(f"测试出错: {e}")
    input("按回车键退出...")
