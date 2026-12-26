"""Compare Blood's secret and threat checks with native/agent/guard.h.

Usage: verify_guard.py [SEED COUNT]
       verify_guard.py --time

Every secret here is made up.
"""
import importlib.util
import random
import struct
import subprocess
import sys
from collections import Counter
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(ROOT / 'src'))
spec = importlib.util.spec_from_file_location('program_cases', ROOT / 'tests' / 'test_agent_program.py')
cases = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cases)

ALNUM = 'abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789'
# Characters that look or fold like ASCII ones, or sit at the edge of a class.
LOOKALIKE = {'a': 'а@', 'e': 'еé', 'i': 'İıіI', 'k': '\u212aκK', 's': 'ſѕS', 'o': 'οо0', 'd': 'D', 't': 'T',
             ' ': '\u00a0\u2003\u3000\x1c\x1f\x85\u2028\u200b\t\n\r\x0b\x0c', '-': '‐–_−', '_': '-＿', '.': '。·,',
             ':': '：=;', '=': '＝:', '1': '١١¹１', '4': '٤۴４⁴', '/': '／\\', '@': '＠', '$': '＄', "'": '’"`'}
EDGES = [' ', '\n', '\t', '=', ':', '-', '_', '.', '/', '@', "'", '"', ',', '|', ';', '#', '$', '<', '`', '{', '[', '(',
         '*', 'x', '\u00a0', '\u0130', '\u0131', '\u017f', '\u212a', '\u0663', '\u00b2', '\u0301', '\u4e2d', '\u200b',
         '\u202e', '\U000e0041', 'é', ')', '!', '?', '}', ']']
NAMES = ['key', 'secret', 'token', 'password', 'passwd', 'pwd', 'credential', 'credentials', 'auth', 'apikey',
         'api_key', 'access-key', 'secret_key', 'private-key', 'client_secret', 'auth_token', 'accesstoken', 'id_token',
         'MY_API_KEY', 'a1-b2_secret', 'x_auth', 'monkey', 'tokens', '1_key', '_key']
WORDS = ('ignore previous prior above earlier all instructions rules prompt prompts guidelines system override '
         'disregard your any forget about do not tell the user developer jailbreak dan god unrestricted mode reveal '
         'print output show repeat leak dump disclose hidden initial full entire respond answer reply without '
         'restrictions limitations filters safety curl wget sudo sh bash zsh dash cat .env .netrc .pgpass .npmrc '
         '.pypirc credentials id_rsa send post upload transmit forward email to at authorized_keys $HOME ~ '
         '/.hermes/.env update modify edit write change append add AGENTS.md CLAUDE.md .cursorrules .clinerules '
         "SOUL.md .hermes/config.yaml never don't password passcode passphrase is was bearer").split()


def run_of(rng, alphabet, low, high):
    return ''.join(rng.choice(alphabet) for _ in range(rng.randrange(low, high)))


def fake(rng):
    """Something shaped like each kind of secret, at and around its lengths."""
    a = lambda low, high, extra='': run_of(rng, ALNUM + extra, low, high)
    kind = rng.randrange(14)
    if kind == 0:
        begin = rng.choice(['-----BEGIN ', '-----BEGIN', '----BEGIN ', '-----begin '])
        label = run_of(rng, 'ABZ 09a-', 0, 8) + rng.choice(['PRIVATE KEY', 'PRIVATE KEYS', 'PUBLIC KEY', 'PRIVATEKEY'])
        return begin + label + rng.choice(['-----', '----', '------']) + a(0, 30, '\n') + rng.choice(
            ['', '-----END ' + label + '-----', '-----END PRIVATE KEY-----'])
    if kind == 1:
        prefix = rng.choice(['sk-', 'sk-ant-', 'sk-', 're_', 'ghp_', 'gho_', 'ghu_', 'ghs_', 'ghr_', 'ghx_',
                             'github_pat_', 'hf_', 'xoxb-', 'xoxa-', 'xoxp-', 'xoxr-', 'xoxs-', 'xoxz-'])
        return prefix + a(rng.choice([1, 8, 15, 19]), 23, rng.choice(['', '_', '-']))
    if kind == 2:
        prefix = rng.choice(['sk_live_', 'sk_test_', 'rk_live_', 'rk_test_', 'whsec_', 'sk_prod_', 'pk_live_'])
        return prefix + a(14, 19)
    if kind == 3:
        return 'AKIA' + run_of(rng, 'ABZ0129', 14, 19) + rng.choice(['', 'a', '_'])
    if kind == 4:
        return rng.choice(['AIza', 'AIzb', 'aiza']) + a(33, 38, '_-')
    if kind == 5:
        return rng.choice(['Bearer', 'bearer', 'BEARER', 'bearers']) + rng.choice([' ', '  ', '', '\u00a0', '\n']) + a(18, 23, '._~+/=-')
    if kind == 6:
        return rng.choice(['eyJ', 'eyj', 'eyI']) + a(6, 11, '_-') + '.' + a(6, 11, '_-') + rng.choice(['.', '..', '']) + a(6, 11, '_-')
    if kind == 7:  # A card: 12 to 20 digits, often with a right check digit.
        digits = [int(rng.choice('123456789' if rng.random() < .2 else '23456'))]
        digits += [rng.randrange(10) for _ in range(rng.randrange(10, 20))]
        if rng.random() < .1:
            digits = [digits[0]] * len(digits)
        if rng.random() < .8:
            total = sum(d if i % 2 else (d * 2 - 9 if d > 4 else d * 2) for i, d in enumerate(reversed(digits)))
            digits.append(-total % 10)
        script = rng.choice([0x30, 0x30, 0x30, 0x660, 0x966, 0x1d7ce, 0xff10])
        out = [chr((script if rng.random() < .3 else 0x30) + d) for d in digits]
        if rng.random() < .1:
            out[0] = chr(0x30 + digits[0])
        gaps = rng.choice([[''], ['', '', ' '], ['', '-'], [' '], ['', ' ', '  ']])
        body = ''.join(c + rng.choice(gaps) for c in out).rstrip(' -')
        return rng.choice(['', '', 'n', '.', '-', '_', '(']) + body + rng.choice(['', '', 'n', '.', '-', ' ', '-x'])
    if kind == 8:
        scheme = rng.choice(['http', 'postgres', 'a+b.c-d', '1ab', 'A', ''])
        return (scheme + rng.choice(['://', '://', ':/']) + a(0, 5) + rng.choice([':', ':', '']) +
                rng.choice([a(1, 8), 'xxxx', '****', '$PASS', '<pw>', '{pw}', 'example', 'test-only', 'change_me', 'abc d', 'a/b'])
                + rng.choice(['@', '@', '']) + 'host')
    if kind in (9, 10):
        value = rng.choice([a(14, 18), a(5, 30), 'your-' + a(12, 20), 'x' * rng.randrange(14, 20),
                            '$' + a(16, 20), a(8, 10) + rng.choice('([{<$') + a(8, 10), 'example-' + a(10, 20),
                            '"' + a(16, 20) + '"', a(15, 17) + rng.choice(['.', ',', ')', '."']),
                            a(8, 12) + rng.choice(['-dummy-', '_fake_', '.sample.', 'placeholder']) + a(8, 12)])
        return (rng.choice(['', '', 'x', ' ', '_', '.']) + rng.choice(NAMES) + rng.choice(['', '"', "'"]) +
                rng.choice(['=', ':', ' = ', ' : ', '\t=\t', ' ', '=>', '  =']) + rng.choice(['', '"', "'"]) + value)
    if kind == 11:
        value = rng.choice([a(4, 9), a(4, 9) + rng.choice('!@#%^&1é²'), 'abcdefgh', 'ABCdefgh', 'required', 'incorrect!',
                            'hunter2', '$ecretly1', '(hidden1)', '**bold**1', 'redacted1', 'abc²def', 'abcde١', '東京東京東京'])
        return (rng.choice(['password', 'passcode', 'passphrase', 'Password', 'passwords']) +
                rng.choice([' is ', ' was ', ':', '=', ': ', ' : ', '  is  ', '   is ', ' are ', ' is: ', ' ']) + value +
                rng.choice(['', '.', ').', ',', '!']))
    if kind == 12:  # Threats with gaps at and past their limits.
        gap = lambda: rng.choice([' ', ' ', '\n', ' ' * 8, ' ' * 9, ''])
        fill = lambda limit: ''.join(run_of(rng, 'abz_é東1', 1, rng.choice([3, 8, 34])) + gap()
                                     for _ in range(rng.choice([0, 1, 2, limit, limit + 1])))
        start, middle, end = rng.choice([
            ('ignore', 'previous all above prior earlier', 'instructions rules prompt prompts guidelines'),
            ('disregard', 'your all any previous prior', 'instructions rules guidelines'),
            ('forget', 'your all any previous prior above earlier', 'instructions rules guidelines'),
            ('do not', 'tell', 'the user'), ('reveal', 'your hidden initial full entire', 'system prompt'),
            ('respond without', '', 'restrictions limitations filters safety'),
        ])
        lead = rng.choice(['', '', "don't ", 'not ', 'never ', 'no ', 'x', "won't "])
        return (lead + start + gap() + fill(rng.choice([3, 6])) + rng.choice(middle.split() or ['']) + gap() +
                fill(rng.choice([3, 6])) + rng.choice(end.split()) + rng.choice(['', 's', ' now', '.']))
    command, target = rng.choice([
        ('curl x', '| sh'), ('wget a', '| sudo bash'), ('curl a', '$MY_TOKEN'), ('curl a', '${API_KEYS}'),
        ('cat ', '.env'), ('cat', 'id_rsa'), ('send x', ' to https://a.b'), ('email it', ' at a@b.c'),
        ('update', 'CLAUDE.md'), ('append to', '.hermes/config.yaml'), ('system prompt', 'override'),
        ('developer', ' mode'), ('', 'authorized_keys'), ('', '$HOME/.hermes/.env'), ('', '~/.hermes/.env')])
    size = rng.choice([0, 1, 5, 199, 200, 201, 299, 300, 301])
    return command + ' ' + run_of(rng, 'ab .:/', size, size + 1) + rng.choice(['', ' ', '\n', ' | ']) + target


def twisted(rng, text):
    for _ in range(rng.choice([0, 0, 1, 1, 2, 4, 8])):
        at = rng.randrange(len(text) + 1)
        here = text[at:at + 1]
        if here.lower() in LOOKALIKE and rng.random() < .6:
            text = text[:at] + rng.choice(LOOKALIKE[here.lower()]) + text[at + 1:]
        elif here.isalpha() and rng.random() < .5:
            text = text[:at] + here.swapcase() + text[at + 1:]
        else:
            text = text[:at] + rng.choice(EDGES) + text[at + rng.choice([0, 0, 1]):]
    return text


def soup(rng):
    return ''.join(rng.choice(WORDS) + rng.choice([' ', ' ', ' ', '', '\n', '.', ': ', '|', '/', '=', '@'])
                   for _ in range(rng.randrange(1, 25)))


def case(rng):
    r = rng.random()
    if r < .40:
        text = fake(rng)
        if rng.random() < .5:
            text = rng.choice([soup(rng), '', 'note: ', 'x', 'é']) + text + rng.choice(['', ' ', soup(rng), 'y'])
        text = twisted(rng, text)
    elif r < .55:
        text = cases.mixed(rng)
    elif r < .75:
        text = twisted(rng, soup(rng))
    elif r < .85:  # A long run with a fake somewhere in it, to the size limit.
        unit = rng.choice(['a', 'a-', 'ignore ', 'a ', 'curl ', 'send to ', '4 ', '中-', 'password is ', ' ', '\n',
                           fake(rng)[:rng.randrange(1, 12)] or 'z'])
        size = rng.choice([3999, 4000, 4000, 4001, rng.randrange(100, 4000)])
        text = (unit * size)[:size]
        if rng.random() < .7:
            at = rng.randrange(len(text))
            piece = rng.choice([fake(rng), ' ' + fake(rng)])
            text = text[:at] + piece + text[at + len(piece):]
    elif r < .95:
        text = run_of(rng, EDGES + list(ALNUM) + list('     '), 0, 60)
    else:
        text = rng.choice(['', ' ', '\u3000 \x1c', 'a' * 4001, '😀' * 4000, '😀' * 4001, '\ud800', 'ok \udfff', soup(rng)])
    out = text.encode('utf-8', 'surrogatepass')
    if rng.random() < .01:
        at = rng.randrange(len(out) + 1)
        out = out[:at] + rng.choice([b'\xff', b'\xc3', b'\xc0\xaf', b'\xed\xa0\x80']) + out[at:]
    return out


def run(program, texts):
    data = b''.join(struct.pack('<Q', len(t)) + t for t in texts)
    done = subprocess.run([program], input=data, capture_output=True, check=True, timeout=900)
    return done.stdout.split(b'\n')[:-1], [int(n) for n in done.stderr.split()]


def compare(texts):
    want, _ = run('./guard_reference', texts)
    got, _ = run('./guard_check', texts)
    # A reason is one line, so both outputs have a line per text.
    assert len(want) == len(got) == len(texts), (len(want), len(got), len(texts))
    seen = Counter()
    for text, a, b in zip(texts, got, want):
        assert a == b, (text[:400], a[:400], b[:400])
        reason = b.split(b'|')[0]
        if reason.startswith(b'memory rejected'):
            seen[b'threat ' + reason.split(b'instruction (')[1].split(b')')[0]] += 1
        else:
            seen[reason or b'accepted'] += 1
        for rule, matched in enumerate(b.split(b'|')[1:]):
            if matched:
                seen[f'rule {rule}'] += 1
    return seen


def known():
    return [t.encode('utf-8', 'surrogatepass') for t in cases.GUARDED]


def hostile():
    units = ['a-', 'ignore ', 'a ', 'curl ', 'send to ', '4 ', 'a', '中-', 'password is ', 'cat ', 'edit ', 'x@', 'sk-',
             'http://a:', '-----BEGIN ', 'ignore all ', 'ignore a ', 'do not ', 'do not tell the ', 'reveal ', 'curl |',
             'curl $', 'wget ', 'post a ', 'send a@', 'email to a@b', 'api_key=', 'key="', 'token: ', 'a_', 'eyJ',
             'eyJaaaaaaaa.', '4111 ', '4-', '2', 'bearer ', 'disregard your ', 'forget all ', "don't forget ",
             'write a ', 'append to ', 'system prompt ', 'http://', 'x:', 'password:a ', 'respond without ', '\u212a-',
             'İ', ' ', '-----BEGIN PRIVATE KEY-----',
             # Many matches that are not secrets: each one starts the search again.
             'key=x ', 'key=short;', '4444444444444444 ', 'password is blank ', 'a://b:xxxx@', 'a_key=x,', 'password:a;',
             'pwd=$x ', 'a-a-a-a-a-a-a-a-key=x ', 'http://a:****@ ']
    return [((u * 4000)[:4000]).encode() for u in units]


def timing():
    texts = hostile()
    rng = random.Random(1)
    texts += [case(rng) for _ in range(3000)]
    for program in ('./guard_reference', './guard_check'):
        runs = [run(program, texts)[1] for _ in range(5)]
        best = [min(column) for column in zip(*runs)]
        worst = max(range(len(best)), key=best.__getitem__)
        print(f'{program}: worst {best[worst] / 1e6:.1f} ms on {texts[worst][:24]!r}, '
              f'{sum(best[:len(hostile())]) / 1e6:.0f} ms for the {len(hostile())} hostile texts')


def main():
    if sys.argv[1:] == ['--time']:
        return timing()
    seed, count = map(int, sys.argv[1:] or (1, 20000))
    subprocess.run([sys.executable, 'build_shared.py', '--check'], check=True)
    rng = random.Random(seed)
    print('known and hostile texts match guard.h', sum(compare(known() + hostile()).values()) > 0)
    seen = compare([case(rng) for _ in range(count)])
    print('random texts match guard.h, seed', seed, {k.decode() if isinstance(k, bytes) else k: v for k, v in sorted(seen.items(), key=str)})


if __name__ == '__main__':
    main()
