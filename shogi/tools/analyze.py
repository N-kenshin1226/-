#!/usr/bin/env python3
"""棋譜（KIF）を解析して、短い要約だけを出力する。

使い方:
  python3 shogi/tools/analyze.py 棋譜.kif [--side b|w] [--time 1500]

- ぴよ将棋・棋桜・将棋ウォーズのKIFに対応（コメント行は無視）
- 自分の手番は対局者名から自動判定（--side で上書き）
- 評価値はすべて「自分から見た値」で表示する
- エンジン（Fairy-Stockfish）がなければ ~/.cache/shogi/ に自動で取得する
"""
import argparse, os, re, subprocess, sys, urllib.request

try:
    import shogi
except ImportError:
    subprocess.run([sys.executable, '-m', 'pip', 'install', '-q', 'python-shogi'], check=True)
    import shogi

MY_NAMES = ['negrowasya', 'わっしゃ', 'プレイヤー']
ENGINE_URL = ('https://github.com/fairy-stockfish/Fairy-Stockfish/releases/download/'
              'fairy_sf_14_0_1_xq/fairy-stockfish-largeboard_x86-64')
ENGINE = os.path.expanduser('~/.cache/shogi/fsf')

Z = '０１２３４５６７８９'
K = '〇一二三四五六七八九'
DROP = {'歩': 'P', '香': 'L', '桂': 'N', '銀': 'S', '金': 'G', '角': 'B', '飛': 'R'}
NAME = {1: '歩', 2: '香', 3: '桂', 4: '銀', 5: '金', 6: '角', 7: '飛', 8: '玉',
        9: 'と', 10: '成香', 11: '成桂', 12: '成銀', 13: '馬', 14: '龍'}
SWING = 300   # これ以上評価値を落とした手を悪手とする
TOP = 8       # 表示する自分の悪手の数（詰み逃しは別枠で全部）
MATE_MAX = 7  # この手数以下の詰みを逃したら必ず表示


# ---------- 棋譜の読み込み ----------
def read_kif(path):
    text = open(path, encoding='utf-8', errors='replace').read()
    head = {}
    moves = []
    for line in text.splitlines():
        m = re.match(r'^(先手|後手)：(.*)$', line)
        if m:
            head[m.group(1)] = m.group(2).strip()
            continue
        m = re.match(r'^\s*\d+\s+(.*)$', line)
        if not m:
            continue
        body = re.sub(r'\(\s*\d+:\d+.*$', '', m.group(1)).replace('　', '').strip()
        if not (body.startswith('同') or body[:1] in Z):
            break  # 投了・詰み・中断など
        moves.append(body)
    return head, moves


def to_usi(board, tokens):
    out, prev = [], None
    for t in tokens:
        if t.startswith('同'):
            to, rest = prev, t[1:]
        else:
            to, rest = (Z.index(t[0]), K.index(t[1])), t[2:]
        sq = f"{to[0]}{'abcdefghi'[to[1] - 1]}"
        if '打' in rest:
            u = DROP[rest[0]] + '*' + sq
        else:
            m = re.search(r'\((\d)(\d)\)', rest)
            u = f"{m.group(1)}{'abcdefghi'[int(m.group(2)) - 1]}" + sq
            piece = rest.split('(')[0]
            if piece.endswith('成') and '不成' not in piece and len(piece) >= 2 and piece[0] != '成':
                u += '+'
        mv = shogi.Move.from_usi(u)
        if mv not in board.legal_moves:
            sys.exit(f'不正な手: {t}（{len(out) + 1}手目）')
        board.push(mv)
        out.append(u)
        prev = to
    return out


def label(board, usi, prev_to):
    mv = shogi.Move.from_usi(usi)
    to = mv.to_square
    sq = '同' if prev_to == to else Z[9 - to % 9] + K[to // 9 + 1]
    if mv.drop_piece_type:
        s = NAME[mv.drop_piece_type] + '打'
    else:
        s = NAME[board.piece_at(mv.from_square).piece_type] + ('成' if mv.promotion else '')
    return sq + s, to


def labels(start_moves, seq):
    b = shogi.Board()
    for u in start_moves:
        b.push_usi(u)
    out, prev = [], (shogi.Move.from_usi(start_moves[-1]).to_square if start_moves else None)
    for i, u in enumerate(seq):
        try:
            l, prev = label(b, u, prev)
        except Exception:
            break
        mark = '▲' if (len(start_moves) + i) % 2 == 0 else '△'
        out.append(mark + l)
        b.push_usi(u)
    return ' '.join(out)


# ---------- エンジン ----------
def engine():
    if not os.path.exists(ENGINE):
        os.makedirs(os.path.dirname(ENGINE), exist_ok=True)
        print('エンジンを取得中…', file=sys.stderr)
        urllib.request.urlretrieve(ENGINE_URL, ENGINE)
        os.chmod(ENGINE, 0o755)
    p = subprocess.Popen([ENGINE], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, bufsize=1)

    def send(s):
        p.stdin.write(s + '\n')

    def wait(t):
        while not p.stdout.readline().startswith(t):
            pass

    send('usi'); wait('usiok')
    send('setoption name UCI_Variant value shogi')
    send(f'setoption name Threads value {os.cpu_count() or 1}')
    send('setoption name Hash value 256')
    send('isready'); wait('readyok')
    return p, send


def evaluate(moves, ms):
    """各局面の評価値（先手から見た値）と読み筋を返す。詰みは±30000。"""
    p, send = engine()
    res = []
    for i in range(len(moves) + 1):
        send('position startpos moves ' + ' '.join(moves[:i]))
        send(f'go movetime {ms}')
        sc, pv = None, []
        while True:
            l = p.stdout.readline()
            m = re.search(r'score (cp|mate) (-?\d+).* pv (.*)', l)
            if m:
                sc, pv = (m.group(1), int(m.group(2))), m.group(3).split()
            if l.startswith('bestmove'):
                break
        sgn = 1 if i % 2 == 0 else -1
        if sc is None:
            res.append({'ev': None, 'mate': None, 'pv': []})
        elif sc[0] == 'cp':
            res.append({'ev': sc[1] * sgn, 'mate': None, 'pv': pv})
        else:
            v = sc[1] * sgn
            res.append({'ev': 30000 if v > 0 else -30000, 'mate': v, 'pv': pv})
        print(f'\r解析中 {i}/{len(moves)}', end='', file=sys.stderr)
    print(file=sys.stderr)
    p.kill()
    return res


# ---------- 出力 ----------
def fmt(v):
    if v is None:
        return '-'
    if abs(v) >= 30000:
        return '詰' if v > 0 else '被詰'
    return f'{v:+d}'


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('kif')
    ap.add_argument('--side', choices=['b', 'w'])
    ap.add_argument('--time', type=int, default=1500, help='1手あたりの思考時間(ms)')
    a = ap.parse_args()

    head, tokens = read_kif(a.kif)
    side = a.side
    if not side:
        for s, key in (('b', '先手'), ('w', '後手')):
            if any(n in head.get(key, '') for n in MY_NAMES):
                side = s
    if not side:
        sys.exit('自分の手番がわかりません。--side b（先手）か --side w（後手）を指定してください')
    me = 1 if side == 'b' else -1
    moves = to_usi(shogi.Board(), tokens)
    r = evaluate(moves, a.time)
    U = [None if x['ev'] is None else x['ev'] * me for x in r]  # 自分から見た値

    print(f"# {head.get('先手', '?')}(先) vs {head.get('後手', '?')}(後)  自分={'先手' if me == 1 else '後手'}  {len(moves)}手")
    print('評価値(10手ごと):', ' '.join(f'{i}:{fmt(U[i])}' for i in range(0, len(U), 10)), f'{len(U) - 1}:{fmt(U[-1])}')

    bad, opp = [], []
    for i in range(1, len(r)):
        if U[i - 1] is None or U[i] is None:
            continue
        drop = U[i - 1] - U[i]
        if (i % 2 == 1) == (me == 1):
            if r[i - 1]['pv'][:1] == [moves[i - 1]]:
                continue  # 最善手を指している（悪化はそれ以前の手が原因）
            mt = r[i - 1]['mate']
            missed = mt is not None and U[i - 1] > 0 and abs(mt) <= MATE_MAX and U[i] < 30000
            if missed or (drop > SWING and U[i] < 30000):
                bad.append((min(drop, 3000), i, missed))
        elif -drop > SWING:
            opp.append((-drop, i))

    def line(i):
        return labels(moves[:i - 1], moves[i - 1:i])

    print('相手の大きな悪手:', ' / '.join(
        f'{i}手目{line(i)}' for _, i in sorted(sorted(opp, reverse=True)[:3], key=lambda x: x[1])) or 'なし')
    shown = sorted([b for b in bad if b[2]] + sorted([b for b in bad if not b[2]], reverse=True)[:TOP],
                   key=lambda x: x[1])
    print(f'自分の悪手（{len(bad)}個中、詰み逃し＋大きい順{TOP}個）:')
    for _, i, missed in shown:
        tag = f' 【{abs(r[i - 1]["mate"])}手詰を逃す】' if missed else ''
        print(f'  {i}手目 {line(i)} {fmt(U[i - 1])}→{fmt(U[i])}{tag}'
              f' / 最善 {labels(moves[:i - 1], r[i - 1]["pv"][:5])}')

    # 局面図：最大の悪手（詰み逃し以外）と、最初の詰み逃し
    picks = sorted([b for b in bad if not b[2] and U[b[1] - 1] < 30000], reverse=True)[:1] + [b for b in bad if b[2]][:1]
    for _, i, _ in sorted(picks, key=lambda x: x[1]):
        b = shogi.Board()
        for u in moves[:i - 1]:
            b.push_usi(u)
        print(f'\n## {i}手目の局面（指す前）\n' + b.kif_str())

if __name__ == '__main__':
    main()
