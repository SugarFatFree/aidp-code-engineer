#!/usr/bin/env python3
"""显式脱敏输出的共用实现；不用于改写配置原值或提交内容。

普通值 >=8 字符保留 3+3，phone/mobile 的 11 位数字保留 3+4，其他非空值
保留 1+1，中段固定 ****。1~2 字符没有可隐藏中段，仅提供一致展示格式。
None/空串原样；已按此格式处理的值幂等。URL、认证头、DSN 按敏感值处理。
格式幂等不证明来源：原始值恰与预览同形时，纯文本不能分辨，须由调用方保留来源。
"""
import json
import re
from urllib.parse import parse_qsl, quote, quote_plus, unquote, urlencode, urlsplit, urlunsplit

_KEY_RE = re.compile(
    r"pass(?:word|wd)?|pwd|secret|token|credential|(?:api|app|private|access)[_-]?key"
    r"|authorization|signature|verify[_-]?code|sms[_-]?code|captcha|phone|mobile"
    r"|email|id[_-]?(?:card|no)|bank[_-]?card|card[_-]?no", re.I)
_PREVIEW = r"[^\s\"'<>;,=&?{}\[\]]{1,3}\*{4}[^\s\"'<>;,=&?{}\[\]]{1,4}"
_PREVIEW_RE = re.compile(r"^.{1,3}\*{4}.{1,4}$", re.S)
_URL = r"(?:[A-Za-z][A-Za-z0-9+.-]*:)?[A-Za-z][A-Za-z0-9+.-]*://[^\s\"'<>\[\]{}]+"
_FIELD = (r"(?P<prefix>(?P<key>[\w.-]+)[\"']?\s*[:=]\s*)"
          r"(?P<value>\"(?:\\.|[^\"\\])*\"|'(?:\\.|[^'\\])*'"
          r"|(?:(?:Bearer|Basic)\s+)?[^\s,;\"'&)}\]]+)")
_PART_RE = re.compile(r"(?P<url>" + _URL + r")|" + _FIELD, re.I)


def sensitive_key(key):
    return bool(_KEY_RE.search(str(key))) or str(key).lower() == "key"


def _canonical_preview(text, key=""):
    """是否为按本契约生成的规范预览（唯此形态可在无来源标记时按形态幂等）。

    规范形态只认 3+3 / phone·mobile 的 3+4 / 1+1；头尾长度不符者视为真值，不跳过。
    无字段名上下文时，纯数字 3+4（11 位手机号脱敏后的形态）也视为规范。
    """
    match = re.fullmatch(r"(.{1,3})\*{4}(.{1,4})", text, re.S)
    if not match:
        return False
    head, tail = match.groups()
    if str(key).lower() in ("phone", "mobile"):
        return len(head) == 3 and len(tail) == 4
    if not key and (len(head), len(tail)) == (3, 4) and head.isdigit() and tail.isdigit():
        return True
    return (len(head), len(tail)) in ((1, 1), (3, 3))


def mask_value(value, key=""):
    """仅接收单个已确认敏感的值；所有可见字符均来自真实首尾。"""
    if value is None or value == "":
        return value
    text = str(value)
    if _canonical_preview(text, key):
        # 只有规范形态才按幂等放行；非规范“形似预览”视为真值，避免明文伪装成掩码。
        return text
    return _hard_mask(text, key)


def _hard_mask(value, key=""):
    """忽略「形似预览」的幂等分支，强制按真实头尾重新遮一次（用于已知来源的真实值）。"""
    if value is None or value == "":
        return value
    text = str(value)
    if str(key).lower() in ("phone", "mobile") and re.fullmatch(r"\d{11}", text):
        return text[:3] + "****" + text[-4:]
    keep = 3 if len(text) >= 8 else 1
    return text[:keep] + "****" + text[-keep:]


def _field_value(value, key, known):
    # 复合字段先拆结构，避免把 URL 外壳当首尾而遗漏内部其它凭据。
    if value is None or value == "":
        return value
    if isinstance(value, list):
        return [_field_value(item, key, known) for item in value]
    if isinstance(value, dict):
        return {k: _field_value(v, k if sensitive_key(k) else key, known) for k, v in value.items()}
    text = str(value)
    if "://" in text:
        masked = mask_text(text, known)
        # URL 外形本身不构成已脱敏证据；敏感字段若内部没遮出规范预览，仍按整串头尾遮。
        if any(_canonical_preview(m.group(0)) for m in re.finditer(_PREVIEW, masked)):
            return masked
        return mask_value(text, key)
    auth = re.fullmatch(r"(Bearer|Basic)(\s+)(.+)", text, re.I)
    if auth:
        return auth[1] + auth[2] + _secret(auth[3], key, known)
    # 字段名本身已确认敏感：known 真值即使形似预览也硬遮，否则才按形态幂等。
    return _secret(value, key, known)


def _mask_query(query, known):
    fields = [(key, _field_value(value, key, known) if sensitive_key(key) else mask_text(value, known))
              for key, value in parse_qsl(query, keep_blank_values=True)]
    return urlencode(fields, safe="*")


def _contains_known(value, known):
    """该值在 known 里登记为真实秘密（形似预览也仍须遮），或不是规范预览形态。"""
    if any(real and real == value for real, _ in known):
        return True
    return not _canonical_preview(value)


def _secret(value, key, known):
    """userinfo/password 等已确认秘密：有来源即硬遮，无来源时形似预览按幂等放行。"""
    return _hard_mask(value, key) if _contains_known(value, known) else mask_value(value, key)


def _mask_url(text, known):
    # JDBC 可在标准 URL 前增加 jdbc:；不把它并入 host。
    prefix = "jdbc:" if text.lower().startswith("jdbc:") else ""
    try:
        parts = urlsplit(text[len(prefix):])
    except ValueError:
        # 非法 netloc 不应让查询凭据旁路；保留定位外壳，查询仍用同一逐值规则。
        safe = re.sub(r"(?<=:)[^/:@\s]+(?=@)",
                      lambda m: _secret(unquote(m[0]), "password", known), text)
        base, marker, rest = safe.partition("?")
        if not marker:
            return safe
        query, fragment_marker, fragment = rest.partition("#")
        suffix = fragment_marker + mask_text(fragment, known) if fragment_marker else ""
        return base + marker + _mask_query(query, known) + suffix
    netloc = parts.netloc
    if "@" in netloc:
        info, host = netloc.rsplit("@", 1)
        if ":" in info:
            user, password = info.split(":", 1)
            info = user + ":" + quote(_secret(unquote(password), "password", known), safe="*")
        else:
            info = quote(_secret(unquote(info), "password", known), safe="*")
        netloc = info + "@" + host
    fragment = mask_text(parts.fragment, known) if parts.fragment else ""
    return prefix + urlunsplit((parts.scheme, netloc, parts.path,
                               _mask_query(parts.query, known), fragment))


def mask_data(value, known=()):
    """嵌套 JSON 按字段处理；保留缺失态、字段及非敏感业务值。"""
    if isinstance(value, dict):
        return {k: _field_value(v, k, known) if sensitive_key(k) else mask_data(v, known)
                for k, v in value.items()}
    if isinstance(value, list):
        return [mask_data(v, known) for v in value]
    return mask_text(value, known) if isinstance(value, str) else value


def _replace_known(text, known):
    replacements = {}
    for value, key in known:
        if value:
            # 已知来源的真实值即使形似预览也必须遮掉：按形态跳过等于把明文放行。
            preview = _hard_mask(value, key)
            replacements[value] = preview
            for encode in (quote, quote_plus):
                replacements[encode(value, safe="")] = encode(preview, safe="*")
    if not replacements:
        return text
    # 一轮扫描完成替换：known 值最长优先、按词边界判定；落在既有预览片段内的位置跳过，
    # 使已脱敏产物（及其内部短值）不被二次处理；输出预览不再参与后续匹配。
    ordered = sorted(replacements, key=len, reverse=True)
    token_re = re.compile("|".join(re.escape(v) for v in ordered))
    # 只有规范预览区间才视为“已脱敏产物”，其内部短值不二次处理；非规范形似预览按真值处理。
    preview_spans = [(m.start(), m.end()) for m in re.finditer(_PREVIEW, text)
                     if _canonical_preview(m.group(0))]
    out, pos = [], 0
    for match in token_re.finditer(text):
        start, end, raw = match.start(), match.end(), match.group(0)
        # 落在既有规范预览内部、且自身不等于该片段的短值跳过，防二次侵蚀；
        # 但 known 真值恰好整体就是该预览时仍须替换（形似预览不等于已脱敏）。
        if raw not in replacements or any(s <= start and end <= e and
                                          text[s:e] != raw for s, e in preview_spans):
            continue
        if len(raw) < 8 and ((start and re.match(r"\w", text[start - 1]))
                             or (end < len(text) and re.match(r"\w", text[end]))):
            continue
        # 字段名是定位结构，不能因刚好等于某个秘密而被改写。
        if re.match(r"[\"']?\s*[:=]", text[end:]):
            continue
        out.append(text[pos:start])
        out.append(replacements[raw])
        pos = end
    out.append(text[pos:])
    return "".join(out)


def mask_text(text, known=()):
    """供已要求脱敏的日志/证据使用；known 是调用方已知的 (真实值, 字段名)。"""
    if text is None or text == "":
        return text
    text = str(text)
    if _canonical_preview(text):
        return text
    try:
        data = json.loads(text)
    except (ValueError, TypeError):
        data = None
    if isinstance(data, (dict, list)):
        return json.dumps(mask_data(data, known), ensure_ascii=False)

    def replace(match):
        if match["url"]:
            return _mask_url(match[0], known)
        key, value = match["key"], match["value"]
        if not sensitive_key(key):
            return match["prefix"] + mask_text(value, known)
        quoted = value[:1] in ("'", '"') and value[-1:] == value[:1]
        raw = value[1:-1] if quoted else value
        if quoted and value.startswith('"'):
            try:
                raw = json.loads(value)
            except ValueError:
                pass
        masked = _field_value(raw, key, known)
        if quoted:
            masked = json.dumps(masked, ensure_ascii=False) if value.startswith('"') else "'" + masked.replace("'", "\\'") + "'"
        return match["prefix"] + masked

    return _replace_known(_PART_RE.sub(replace, text), known)


def _embedded_values(text):
    """连接串里的秘密可能被驱动拆出后单独报错，沿同一字段/URL语法登记。"""
    for match in _PART_RE.finditer(text):
        if match["url"]:
            url = match[0]
            try:
                parts = urlsplit(url[5:] if url.lower().startswith("jdbc:") else url)
            except ValueError:
                continue
            if parts.password:
                yield unquote(parts.password), "password"
            for key, value in parse_qsl(parts.query, keep_blank_values=True):
                if sensitive_key(key) and value:
                    yield value, key
                yield from _embedded_values(value)
        else:
            value = match["value"]
            if value[:1] in ("'", '"') and value[-1:] == value[:1]:
                value = value[1:-1]
            if sensitive_key(match["key"]) and value:
                auth = re.fullmatch(r"(?:Bearer|Basic)\s+(.+)", value, re.I)
                yield auth[1] if auth else value, match["key"]
            yield from _embedded_values(value)


def make_masker(context):
    """收集连接配置中的已知敏感值，返回供日志调用的统一 masker。"""
    known = []

    def collect(node):
        if isinstance(node, dict):
            for key, value in node.items():
                if sensitive_key(key) and isinstance(value, (str, int)) and str(value):
                    known.append((str(value), key))
                collect(value)
        elif isinstance(node, list):
            for value in node:
                collect(value)
        elif isinstance(node, str):
            known.extend(_embedded_values(node))

    collect(context)
    return lambda text: mask_text(text, known)
