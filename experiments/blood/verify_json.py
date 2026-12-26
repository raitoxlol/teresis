"""Compare Blood's JSON reader and writer with native/agent/json.h.

Usage: verify_json.py [SEED COUNT]
"""
import json
import random
import struct
import subprocess
import sys
from collections import Counter

PIECES = ['{', '}', '[', ']', ':', ',', '"', '\\', 'u', 'true', 'false', 'null', 'tru', 'nul', ' ', '\t', '\n', '\r',
          '\f', '\v', '0', '1', '9', '-', '+', '.', 'e', 'E', 'a', 'F', 'g', '\\n', '\\b', '\\f', '\\r', '\\t', '\\/',
          '\\"', '\\\\', '\\x', '\\u', '\\u0041', '\\u00e9', '\\ud800', '\\udc00', '\\udbff\\udfff', '\\ud83d\\ude00',
          '\\uD800\\u0041', '\\ud800\\ud800', '\\u12', '\\u+123', '\\u0000', 'é', '東', '😀', '\x7f', '\x01', '\0',
          '\u2028', '"a":', '{"a":1,', '1e5', '-0', '007', '1.', '.5']
RAW = [b'\x80', b'\xbf', b'\xc0\xaf', b'\xc2', b'\xc2\x20', b'\xe0\x9f\x80', b'\xed\xa0\x80', b'\xed\xbf\xbf',
       b'\xee\x80\x80', b'\xf0\x8f\x80\x80', b'\xf4\x90\x80\x80', b'\xf5\x80\x80\x80', b'\xff', b'\xe6\x9d',
       b'\xf0\x9f\x98', b'\xef\xbf\xbf', b'\xf4\x8f\xbf\xbf', b'\xdf\xbf', b'\xe0\xa0\x80']
STRINGS = ['', 'a', 'id', 'jsonrpc', '2.0', 'é', '東京', '😀', '\x00\x1f\x7f', '\ud800', '\udfff', 'a"b\\c/d\b\f\n\r\t',
           '\u2028\u2029', '\uffff', '\U0010ffff', '\x80\u07ff\u0800']
NUMBERS = ['0', '-0', '1', '-1', '10', '1.0', '1.50', '1e1', '1E+10', '1e-10', '123456789012345678901234567890',
           '9223372036854775807', '-0.0', '0e0', '01', '1.e1', '+1', '- 1', '1e', '.1', 'NaN', 'Infinity']


def made(rng, depth=0):
    r = rng.random()
    if depth > 4 or r < .4:
        return rng.choice(['true', 'false', 'null', rng.choice(NUMBERS), text(rng), text(rng)])
    gap = lambda: rng.choice(['', '', ' ', '\n', '\t\r '])
    if r < .7:
        return '[' + ','.join(gap() + made(rng, depth + 1) + gap() for _ in range(rng.randrange(4))) + gap() + ']'
    return '{' + ','.join(gap() + text(rng) + gap() + ':' + made(rng, depth + 1) for _ in range(rng.randrange(5))) + '}'


def text(rng):
    value = ''.join(rng.choice(STRINGS) for _ in range(rng.randrange(3)))
    out = json.dumps(value, ensure_ascii=rng.random() < .5 or any('\ud800' <= c <= '\udfff' for c in value))
    return out.replace('\\u00', '\\u00' if rng.random() < .5 else '\\U00', 1) if rng.random() < .03 else out


def nested(rng):
    depth = rng.choice([1, 62, 63, 64, 65, 66, 67, 100, 2000])
    kinds = [rng.choice(['[', '{"a":']) for _ in range(depth)]
    inner = rng.choice(['', '1', '"x"', '[]', '{}'])
    return ''.join(kinds) + inner + ''.join(']' if k == '[' else '}' for k in reversed(kinds))


def case(rng):
    r = rng.random()
    if r < .08:
        return nested(rng).encode()
    if r < .2:
        return ''.join(rng.choice(PIECES) for _ in range(rng.randrange(12))).encode('utf-8', 'surrogatepass')
    out = made(rng).encode('utf-8', 'surrogatepass')
    if r < .35:  # Put bytes that are not UTF-8 inside a string.
        out = b'["' + b''.join(rng.choice(RAW + [b'a', b'\\u0041', 'é'.encode()]) for _ in range(rng.randrange(1, 5))) + b'"]'
    for _ in range(rng.choice([0, 0, 0, 1, 1, 2, 5])):
        at = rng.randrange(len(out) + 1)
        piece = rng.choice(RAW) if rng.random() < .2 else rng.choice(PIECES).encode()
        out = out[:at] + piece + out[at + rng.randrange(3):]
    return out


FIXED = [b'', b' ', b'{}', b'[]', b'""', b'{"a":1,"b":2,"a":3}', b'{"a":{"a":1,"a":2},"\\u0061":[]}', b'"\\ud800"',
         b'"\\ud800\\udc00"', b'"\\udc00\\ud800"', b'"\\ud800x"', b'"\\ud800\\n"', b'"\\ud800\\u12"',
         b'"\\ud800\\ud800\\udc00"', b'[1,]', b'{"a":1,}', b'[1 2]', b'{a:1}', b'{"a" 1}', b'nullx', b'1 2', b'"\x7f"',
         b'"\x1f"', b'\xef\xbb\xbf{}', b'-', b'-a', b'00', b'0.0e+0', b'"\\/"', b'"abc', b'"abc\\', b'{"":""}',
         b'[' * 64 + b']' * 64, b'[' * 65 + b']' * 65, b'[' * 66 + b']' * 66, b'[' * 65 + b'1' + b']' * 65,
         b'[' * 100000] + [b'"' + r + b'"' for r in RAW] + [n.encode() for n in NUMBERS]


def run(program, cases):
    data = b''.join(struct.pack('<Q', len(c)) + c for c in cases)
    return subprocess.run([program], input=data, capture_output=True, check=True, timeout=600).stdout.split(b'\n')[:-1]


def main():
    seed, count = map(int, sys.argv[1:] or (1, 20000))
    rng = random.Random(seed)
    cases = FIXED + [case(rng) for _ in range(count)]
    want, got = run('./json_reference', cases), run('./json_check', cases)
    assert len(want) == len(got) == len(cases), (len(want), len(got), len(cases))
    seen = Counter()
    for c, a, b in zip(cases, got, want):
        assert a == b, (c[:300], a[:300], b[:300])
        seen['refused' if b == b'parse error' else 'read'] += 1
    assert min(seen.values()) > count // 5, seen
    print('JSON matches json.h, seed', seed, dict(seen))


if __name__ == '__main__':
    main()
