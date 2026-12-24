"""Commands の画像検知の表を読む（ソースは実行も変更もしない）。

読める書き方は 3 つ。
- .py の IMAGE_DETECTION_TARGETS／IMAGE_DETECTION_OPERATORS（class の中＝ZA_story、モジュール直下＝SSR_Story v3）
- その .py の隣の image_targets.txt（SSR_Story v3。クリア後のフォルダーの表も、実行時と同じ順に重ねる）
- ZA_story の「A＋文字」の見本（ActionPrompts/catalog.json）。IN_MARKER などは、実行時は表ではなくこの見本で判定する
"""
import ast
import copy
import json
import re
from functools import lru_cache
from pathlib import Path

SERIAL_ROOT = Path(__file__).resolve().parents[1] / 'SerialController'
COMMANDS = SERIAL_ROOT / 'Commands/PythonCommands'
ZA_SOURCE = COMMANDS / 'ZA/ZA_story/ZA_story.py'
SSR_SOURCE = COMMANDS / 'SSR/SSR3_Story_v3/Command/SSR_Story.py'
TARGETS, OPERATORS = TABLES = ('IMAGE_DETECTION_TARGETS', 'IMAGE_DETECTION_OPERATORS')
CONSTANTS = (ast.Constant, ast.List, ast.Tuple, ast.BinOp, ast.Name, ast.UnaryOp)
CHANGES = ('update', 'setdefault', 'pop', 'popitem', 'clear')

# image_targets.txt（SSR_Story.py の parse_image_targets・load_image_targets と同じ書式と重ね方）
IMAGE_FILE = 'image_targets.txt'
IMAGE_HEADER = '#!ssr-images 1'
IMAGE_USES = '#!uses '
IMAGE_NAME = re.compile(r'^[A-Z0-9_]+$')
IMAGE_OPERATOR = re.compile(r'^(OR|AND|AT_LEAST_[1-9][0-9]*)$')
AFTER_STORY = 'Extended/クリア後'

# ZA_story のフィールドチェックの関数。どの画像の and／or かは関数から読む（書き写すと、関数が変わった時に古くなる）
ZA_FIELD, ZA_NO_BATTLE = 'ZA_story_Template_Field_HardGaurd', 'ZA_no_battle_filed_check_HardGaurd'
ZA_BATTLE = 'POKEMON_ZA_BATTLE_BALL_CHECK', 'POKEMON_ZA_ESCAPE'

# ZA_story の「A＋文字」の見本（LocalFunction/ActionPromptCheck.py と同じ一覧と選び方）
PROMPTS = SERIAL_ROOT / 'Template/ZA_Story_PIC/ActionPrompts/catalog.json'
PROMPT_KEYS = ('template_path', 'mask_path', 'template_crop', 'crop', 'threshold', 'use_gray', 'match_mode', 'exclude_regions')
ANY_PROMPT = ('POKEMON_ZA_OTHER_A_MARKER', 'POKEMON_ZA_DOOR_A')  # どの「A＋文字」でもよい名前
PROMPT_NAME = re.compile(r'POKEMON_ZA_(IN_MARKER|OUT_MARKER|CHAT_MARKER|HASHIGO_ICON|INVESTIGATE_MARKER|DOOR_A|OTHER_A_MARKER|RESEARCH_A)'
                         r'|(ZA_STORY_COMMON_)?ZA_RESEARCH_A')

# 表の画像の一致だけでは、実行時の判定と同じにならない名前。画面にそう出す。
RUNTIME_NOTES = [(re.compile(pattern), text) for pattern, text in (
    (r'POKEMON_ZA_(MOVEPOINT_PIC_W_ZONE(8|10|18)|[1-4]_SELECT(_SELECT|_TUTORIAL)?)', '実行時は、画像が合った後に別の確認もします'),
    (r'SSR3_(TRADE|FARM_BOX)_COUNT_R\d+_\w+', '実行時は、数字だけを白黒にした画面と比べます（この結果とは違います）'),
    (r'SSR3_(TRADE_FOLDER_\w+|FARM_ENEMY_HP)', '実行時は、別の方法で判定します（この結果とは違います）'),
    (r'SSR3_AFTER_FOLDER_NAME_\w+', '実行時は、一覧の5行とも調べます（ここでは1行目だけです）'))]


def runtime_note(name, path):
    """この登録名の、実行時の判定との違い（無ければ空）。「名前 [1]」のような見本の名前でもよい。path は使う見本の画像。"""
    name = name.split(' [')[0]
    if PROMPT_NAME.fullmatch(name) and Path(path).parent != PROMPTS.parent:  # 登録ライブラリや、前の版で追加した条件
        return '実行時は、「A＋文字」の別の見本で判定します（「ZA_story」で読み込んだ登録画像なら同じです）'
    return next((text for pattern, text in RUNTIME_NOTES if pattern.fullmatch(name)), '')


def absolute(path, base=SERIAL_ROOT):
    """Commands の表と同じく、相対パスは SerialController から見た場所とみなす。"""
    path = Path(path)
    return str(path if path.is_absolute() else (Path(base) / path).resolve())


def image_node(variant, name='画像', base=SERIAL_ROOT):
    spec = copy.deepcopy(variant)
    for key in ('template_path', 'mask_path'):
        if spec.get(key):
            spec[key] = absolute(spec[key], base)
    if 'template_path' not in spec:
        raise ValueError('見本の画像（template_path）がありません: ' + name)
    return {'op': 'image', 'name': name, 'variant': spec}


def target_node(name, variants, operator='OR', base=SERIAL_ROOT):
    children = [image_node(v, '{} [{}]'.format(name, i + 1), base) for i, v in enumerate(variants)]
    if not children:
        raise ValueError('条件画像がありません: ' + name)
    node = {'op': 'all' if operator == 'AND' else 'any', 'name': name, 'children': children}
    if str(operator).startswith('AT_LEAST_'):
        node.update(op='atleast', count=int(operator.rsplit('_', 1)[1]))
    return node


def _value(node, names):
    """リテラル・文字列や一覧の足し算・前に出てきた定数の名前だけを値にする。"""
    if isinstance(node, ast.Name):
        if node.id in names:
            return copy.deepcopy(names[node.id])
        raise ValueError('{}行目の {} は定数として読めません'.format(node.lineno, node.id))
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left, right = _value(node.left, names), _value(node.right, names)
        if type(left) is type(right) and isinstance(left, (str, list, tuple)):
            return left + right
    elif isinstance(node, (ast.List, ast.Tuple)):
        values = [_value(item, names) for item in node.elts]
        return values if isinstance(node, ast.List) else tuple(values)
    elif isinstance(node, ast.Dict) and None not in node.keys:
        return {_value(key, names): _value(value, names) for key, value in zip(node.keys, node.values)}
    try:
        return ast.literal_eval(node)
    except (ValueError, TypeError):
        raise ValueError('{}行目の書き方を読めません'.format(getattr(node, 'lineno', '?'))) from None


def _table(node, names, label, problems):
    """表を 1 登録ずつ読む。読めない登録は problems に残し、黙って落とさない。"""
    result = {}
    if isinstance(node, ast.Name) and node.id in TABLES:
        return result  # class の中で同じ表を指しているだけ（SSR_Story v3）
    if not isinstance(node, ast.Dict):
        problems.append('{}: {}行目の書き方を読めません'.format(label, node.lineno))
        return result
    for key, value in zip(node.keys, node.values):
        name = '**' if key is None else getattr(key, 'value', '?')
        try:
            if key is None:
                result.update(_value(value, names))
            else:
                result[_value(key, names)] = _value(value, names)
        except (ValueError, TypeError) as error:
            problems.append('{}: {}'.format(name, error))
    return result


def _changes_table(node):
    """表を書き換える文か（関数と class の中は見ない）。"""
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
        return False
    if isinstance(node, ast.Call):
        method = node.func
        if (isinstance(method, ast.Attribute) and method.attr in CHANGES
                and isinstance(method.value, ast.Name) and method.value.id in TABLES):
            return True
    elif isinstance(node, (ast.Name, ast.Subscript)) and isinstance(node.ctx, (ast.Store, ast.Del)):
        name = node.value if isinstance(node, ast.Subscript) else node
        if isinstance(name, ast.Name) and name.id in TABLES:
            return True
    return any(_changes_table(child) for child in ast.iter_child_nodes(node))


def _asked_table(node):
    """自動で書き足される「if '表の名前' in locals():」の、表の名前（違う書き方なら None）。"""
    test = getattr(node, 'test', None)
    if (isinstance(node, ast.If) and isinstance(test, ast.Compare) and isinstance(test.left, ast.Constant)
            and test.left.value in TABLES and ast.unparse(test).endswith(' in locals()') and isinstance(test.ops[0], ast.In)):
        return test.left.value
    return None


def _read_body(body, names, tables, problems, assigned):
    for node in body:
        if (isinstance(node, (ast.Assign, ast.AnnAssign)) and node.value is not None
                and all(isinstance(target, ast.Name) for target in getattr(node, 'targets', None) or [node.target])):
            for target in node.targets if isinstance(node, ast.Assign) else [node.target]:
                if target.id in TABLES:
                    assigned.add(target.id)
                    tables[target.id].update(_table(node.value, names, target.id, problems))
                    continue
                names.pop(target.id, None)
                if isinstance(node.value, CONSTANTS):
                    try:
                        names[target.id] = _value(node.value, names)
                    except ValueError:
                        pass  # 表が使っていれば、その登録の所で知らせる
        elif _asked_table(node):
            _read_body(node.body if _asked_table(node) in assigned else node.orelse, names, tables, problems, assigned)
        elif _changes_table(node):
            call = getattr(node, 'value', None)
            if (isinstance(node, ast.Expr) and isinstance(call, ast.Call) and call.func.attr == 'update'
                    and len(call.args) == 1 and not call.keywords):
                name = call.func.value.id
                tables[name].update(_table(call.args[0], names, name, problems))
            else:
                problems.append('{}行目: 画像の表を変える書き方を読めません'.format(node.lineno))


def _prompt_names(body):
    """image_check が、表の見本ではなく「A＋文字」の見本（check_action_prompt）で判定する名前。"""
    for function in body:
        if isinstance(function, ast.FunctionDef) and function.name == 'image_check':
            for node in ast.walk(function):
                if isinstance(node, ast.If) and any(getattr(inner, 'attr', '') == 'check_action_prompt' for inner in ast.walk(node)):
                    texts = [inner.value for inner in ast.walk(node.test) if isinstance(inner, ast.Constant)]
                    return [text for text in texts if isinstance(text, str) and IMAGE_NAME.match(text) and not text.endswith('_')]
    return []


def _prompt_nodes(names, problems):
    """「A＋文字」の見本で判定する名前の条件（ActionPromptCheck.select_candidates と同じ選び方の OR）。"""
    try:
        rows = json.loads(PROMPTS.read_text(encoding='utf-8-sig'))['candidates'] if names else []
    except (OSError, ValueError, KeyError) as error:
        problems.append('「A＋文字」の見本の一覧を読めません（{}）: {}'.format('・'.join(names), error))
        return {}
    nodes = {}
    for name in names:
        picture = 'ZA_RESEARCH_A' if name in ('POKEMON_ZA_RESEARCH_A', 'ZA_STORY_COMMON_ZA_RESEARCH_A') else name
        try:
            chosen = [row for row in rows if name in ANY_PROMPT or picture == row['picture'] or picture in row.get('pictures', ())]
            node = target_node(name, [{key: row[key] for key in PROMPT_KEYS if row.get(key) is not None} for row in chosen])
            for child, row in zip(node['children'], chosen):
                child['name'] = '{} [{}]'.format(name, row['id'])
            nodes[name] = node
        except (ValueError, TypeError, KeyError) as error:
            problems.append('{}: 「A＋文字」の見本を読めません: {}'.format(name, error))
    return nodes


@lru_cache(maxsize=4)
def _parse_source(path, _mtime, _size):
    """.py の中の表。ZA_story は 350 万文字あり構文の解析に数秒かかるので、変わっていなければ 2 回目からは覚えた結果を使う。"""
    tables, problems, names, prompts = {name: {} for name in TABLES}, [], {}, []
    tree = ast.parse(path.read_text(encoding='utf-8-sig'))
    _read_body(tree.body, names, tables, problems, set())
    for cls in [node for node in tree.body if isinstance(node, ast.ClassDef)]:
        _read_body(cls.body, dict(names), tables, problems, set())
        prompts += _prompt_names(cls.body)
    return tables, problems, prompts


def _vision_file(vision, relative):
    path = Path(relative)
    if not relative or path.is_absolute() or '..' in path.parts or not (vision / path).is_file():
        raise ValueError('画像がありません: ' + (relative or '（空）'))
    return str((vision / path).resolve())


def _parse_image_file(path, vision, problems):
    """image_targets.txt の 1 つ。戻り値は (名前 → 見本の一覧, 名前 → まとめ方)。"""
    label = path.parent.name + '/' + path.name
    lines = path.read_text(encoding='utf-8-sig').splitlines()
    if not lines or lines[0].strip() != IMAGE_HEADER:  # 実行時も開始できない。.py の前の見本だけで続けない
        raise ValueError('{}: 1行目が {} ではありません'.format(label, IMAGE_HEADER))
    targets, operators, broken = {}, {}, set()
    for number, line in enumerate(lines[1:], 2):
        if not line.strip() or line.startswith('#'):
            continue
        name = line.split('\t')[0].strip()
        try:
            if line.startswith('@op'):
                parts = line.split()
                name = parts[1] if len(parts) > 1 else name
                if len(parts) != 3 or not IMAGE_OPERATOR.match(parts[2]):
                    raise ValueError('まとめ方は「@op 名前 OR／AND／AT_LEAST_n」です')
                operators[parts[1]] = parts[2]
                continue
            columns = [column.strip() for column in line.split('\t')]
            if not 4 <= len(columns) <= 6 or not IMAGE_NAME.match(columns[0]):
                raise ValueError('列か名前の書き方が違います')
            name, template, crop, threshold, mask, color = columns + ['', 'gray'][len(columns) - 4:]
            rect, limit = [int(value) for value in crop.split(',')], float(threshold)
            if (len(rect) != 4 or not (0 <= rect[0] < rect[2] <= 1280 and 0 <= rect[1] < rect[3] <= 720)
                    or not 0 < limit <= 1 or color not in ('gray', 'color')):
                raise ValueError('探す範囲・しきい値・色のどれかが違います')
            variant = {'template_path': _vision_file(vision, template), 'crop': rect, 'threshold': limit,
                       'use_gray': color == 'gray', 'show_position': False}
            if mask:
                variant['mask_path'] = _vision_file(vision, mask)
            targets.setdefault(name, []).append(variant)
        except ValueError as error:
            problems.append('{} {}行目 {}: {}'.format(label, number, name, error))
            broken.add(name)
    for name in broken:  # 読めた行だけや、.py の前の見本では、実行時と違う条件になる。名前ごと外す
        targets[name] = []
    return targets, operators


def _image_files(root, problems):
    """重ねる image_targets.txt（重ねる順）と、その画像のフォルダー。"""
    files = [(root / IMAGE_FILE, root / 'vision')] if (root / IMAGE_FILE).is_file() else []
    after = root / AFTER_STORY
    if (after / 'operations.txt').is_file() and (after / IMAGE_FILE).is_file():
        vision = root / 'Extended/vision'
        for line in (after / IMAGE_FILE).read_text(encoding='utf-8-sig').splitlines():
            if line.startswith(IMAGE_USES):
                used = after.parent / line[len(IMAGE_USES):].strip() / IMAGE_FILE
                if used.is_file():
                    files.append((used, vision))
                else:
                    problems.append('{}/{}: #!uses の表がありません: {}'.format(after.name, IMAGE_FILE, used.parent.name))
        files.append((after / IMAGE_FILE, vision))
    return files


def read_targets(path):
    """画像検知の表を読む。戻り値は (名前 → 条件の木, 読めなかった登録の説明の一覧)。"""
    path = Path(path)
    state = path.stat()
    tables, problems, prompts = copy.deepcopy(_parse_source(path, state.st_mtime_ns, state.st_size))
    if tables[TARGETS]:
        for file, vision in _image_files(path.resolve().parent, problems):
            found, joined = _parse_image_file(file, vision, problems)
            for name in found:  # 同じ名前は見本もまとめ方も置き換える
                tables[OPERATORS].pop(name, None)
            tables[TARGETS].update(found)
            tables[OPERATORS].update(joined)
            problems += ['{}: @op の名前がありません: {}'.format(file.name, name) for name in joined if name not in tables[TARGETS]]
    nodes = {}
    for name, variants in tables[TARGETS].items():
        if not variants or name in prompts:
            continue
        try:
            nodes[name] = target_node(name, variants, tables[OPERATORS].get(name, 'OR'))
        except (ValueError, TypeError, AttributeError) as error:
            problems.append('{}: {}'.format(name, error))
    nodes.update(_prompt_nodes(prompts, problems))
    return nodes, problems


def source_targets(path):
    """Read literal registrations without importing/running a Commands module."""
    return read_targets(path)[0]


def _method(path, name):
    """ソースの class の中の関数 1 つ（ZA_story 全体の構文の解析は数秒かかるので、その関数の所だけを読む）。"""
    found = re.search(r'^    def {}\(.*?(?=^    (?:def|class|@)|^[^\s#]|\Z)'.format(name), path.read_text(encoding='utf-8-sig'), re.M | re.S)
    try:
        return ast.parse('class _:\n' + found[0]).body[0].body[0]
    except (TypeError, SyntaxError):
        raise ValueError('{} の {} を読めません'.format(path.name, name)) from None


def _images(node):
    """この関数や式が image_check で見る画像の名前。"""
    return {call.args[0].value for call in ast.walk(node) if isinstance(call, ast.Call) and call.args
            and getattr(call.func, 'attr', '') == 'image_check' and isinstance(call.args[0], ast.Constant)}


def _require_images(path, expected):
    """実行時の関数が見る画像が、ここで作る条件と同じか確かめる。変わっていたら、古い条件で判定せずに知らせる。"""
    for name, images in expected.items():
        if _images(_method(path, name)) != set(images):
            raise ValueError('{} の {} が見る画像が変わったので、条件を作れません'.format(path.name, name))


def _condition(node, nodes):
    """image_check を and／or／not でつないだ式を、条件の木にする。mode は、指定が無い時の 0 とみなす。"""
    if isinstance(node, ast.Call) and len(node.args) == 1 and not node.keywords:
        called = ast.unparse(node.func)
        if called == 'bool':
            return _condition(node.args[0], nodes)
        if called == 'self.image_check' and isinstance(node.args[0], ast.Constant):
            return copy.deepcopy(nodes[node.args[0].value])
    if isinstance(node, ast.Compare) and ast.unparse(node) in ('mode == 0', 'mode == 1'):
        return ast.unparse(node) == 'mode == 0'
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
        child = _condition(node.operand, nodes)
        return not child if isinstance(child, bool) else {'op': 'not', 'name': '', 'children': [child]}
    if isinstance(node, ast.BoolOp):
        every = isinstance(node.op, ast.And)
        parts = [_condition(part, nodes) for part in node.values]
        if any(part is (not every) for part in parts):
            return not every
        parts = [part for part in parts if part is not every] or [every]
        return parts[0] if len(parts) == 1 else {'op': 'all' if every else 'any', 'name': '', 'children': parts}
    raise ValueError('ZA_story のフィールドチェックの式を読めません: ' + ast.unparse(node)[:80])


def za_field(nodes, helper=False):
    """ZA の非戦闘フィールド HARD CHECK（保存した 1 コマの画像条件）。helper は、レベリング補助機の時の画像の組。"""
    battle = {'op': 'any', 'name': '戦闘表示', 'children': [copy.deepcopy(nodes[name]) for name in ZA_BATTLE]}
    _require_images(ZA_SOURCE, {ZA_NO_BATTLE: ZA_BATTLE + ('POKEMON_ZA_EYE_CHECK_HIGH_POKE',)})
    body = _method(ZA_SOURCE, ZA_FIELD).body
    if (len(body) != 2 or not all(isinstance(part, ast.If) for part in body) or 'LEVEL_SUPPORT_HELPER' not in ast.unparse(body[0].test)
            or not isinstance(body[0].body[0], ast.Return)
            or [ast.unparse(line) for line in body[1].body + body[1].orelse] != ['return True', 'return False']):
        raise ValueError('ZA_story の {} の書き方が変わったので、条件を作れません'.format(ZA_FIELD))
    tree = _condition(body[0].body[0].value if helper else body[1].test, nodes)
    parts = tree['children'] if (tree['op'], tree['name']) == ('all', '') else [tree]
    for part, label in zip(parts, ('フィールド表示', '手持ちアイコン')):
        part['name'] = part['name'] or label
    return {'op': 'all', 'name': 'HARD CHECK（保存動画の画像条件{}）'.format('・レベリング補助機' if helper else ''),
            'children': parts + [{'op': 'not', 'name': '戦闘表示を除外', 'children': [battle]}]}


def outdated(rule):
    """ZA のフィールドチェックとして保存した条件の画像の組が、今の ZA_story の関数と違う時の断り書き（ほかの条件や、同じ時は空）。"""
    if Path((rule.get('origin') or {}).get('path') or '') != ZA_SOURCE:
        return ''
    try:
        wanted = _images(_method(ZA_SOURCE, ZA_FIELD).body[1].test) | set(ZA_BATTLE)
    except (OSError, ValueError, AttributeError, IndexError):
        return ''  # 読めない理由は、条件を追加する時に知らせる
    used, waiting = set(), [rule['condition']]
    while waiting:
        node = waiting.pop()
        waiting += node.get('children', [])
        if node['op'] == 'image':
            used.add(node.get('name', '').split(' [')[0])
    missing = sorted(wanted - used)
    return '' if used == wanted else 'この条件の画像の組は、今の ZA_story のフィールドチェックと違います{}。「切り抜き条件」→「新しい条件」で追加し直せます。'.format(
        '（足りない画像: {}{}）'.format('・'.join(missing[:2]), ' ほか{}件'.format(len(missing) - 2) if len(missing) > 2 else '') if missing else '')


def ssr_field(nodes, keyword=False):
    """SSR_Story v3 の Vision.field_visible: メニューのボタンが見えていて、会話窓が無い。"""
    children = [copy.deepcopy(nodes['SSR3_FIELD_MENU']),
                {'op': 'not', 'name': '会話窓を除外', 'children': [copy.deepcopy(nodes['SSR3_TALK_WINDOW'])]}]
    if keyword:
        children.append(copy.deepcopy(nodes['SSR3_FIELD_KEYWORD']))
    _require_images(SSR_SOURCE, {'field_visible': ('SSR3_FIELD_MENU', 'SSR3_FIELD_KEYWORD'),
                                 'window_visible': ('SSR3_TALK_WINDOW', 'SSR3_TALK_PORTRAIT')})
    return {'op': 'all', 'name': 'フィールド（メニューあり・会話窓なし{}）'.format('・キーワードあり' if keyword else ''),
            'children': children}


def ssr_battle(nodes):
    """SSR_Story v3 の Vision.battle_visible: 戦闘中か、カスタム画面。"""
    names = 'SSR3_BATTLE_ACTIVE', 'SSR3_BATTLE_CUSTOM'
    children = [copy.deepcopy(nodes[name]) for name in names]
    _require_images(SSR_SOURCE, {'battle_visible': names})
    return {'op': 'any', 'name': '戦闘の画面（戦闘中かカスタム画面）', 'children': children}


def presets(nodes, problems):
    """読み込んだ表から作れる、まとめた条件（フィールドチェックなど）。名前 → 条件の木。作れない理由は problems に足す。"""
    result = {}
    for label, build in (('★ ZA フィールドチェック（非戦闘 HARD CHECK）', za_field),
                         ('★ ZA フィールドチェック（レベリング補助機）', lambda n: za_field(n, True)),
                         ('★ SSR v3 フィールドチェック（メニューあり・会話窓なし）', ssr_field),
                         ('★ SSR v3 フィールドチェック（キーワードのボタンもあり）', lambda n: ssr_field(n, True)),
                         ('★ SSR v3 戦闘の画面', ssr_battle)):
        try:
            result[label] = build(nodes)
        except KeyError:
            continue  # この Commands の表には無い
        except (OSError, ValueError) as error:
            problems.append('{}: {}'.format(label, error))
    return result
