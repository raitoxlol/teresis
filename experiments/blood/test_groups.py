import subprocess
from struct import pack


def number(n):
    return pack('<Q', n)


def field(data):
    return number(len(data)) + data


def checksum(data):
    c = 0xffffffff
    for b in data:
        c ^= b
        for _ in range(8):
            c = (c >> 1) ^ ((c & 1) * 0x82f63b78)
    return number(c ^ 0xffffffff)


def frame(seq, body):
    header = number(seq) + number(len(body)) + checksum(body)
    return header + checksum(header) + body + b'COMMIT08'


def test_groups():
    prefix = b'GRUP0001'
    pair = prefix + number(2) + field(b'a') + field(b'b')
    group = frame(1, pair)
    cases = [(group + frame(3, b'c'), b'2 0'),
             (group + frame(2, b'c'), b'invalid'),
             (group[:-1], f'0 {len(group)-1}'.encode())]
    for body in (prefix, prefix + number(0), pair[:-1], pair + b'x',
                 prefix + number(1) + number(100)):
        cases.append((frame(1, body), b'invalid'))
    for data, expected in cases:
        result = subprocess.check_output(['./inspect'], input=b'TRAG0001' + data)
        assert result.strip() == expected, (result, expected)


if __name__ == '__main__':
    test_groups()
