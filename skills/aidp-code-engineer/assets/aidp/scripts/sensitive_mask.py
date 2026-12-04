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


def mask_value(value, key=""):
    """仅接收单个已确认敏感的值；所有可见字符均来自真实首尾。"""
    if value is None or value == "":
        return value
    text = str(value)
    if _PREVIEW_RE.fullmatch(text):
        return text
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
        # URL 外形本身不构成已脱敏证据；敏感字段若未找到内部秘密，仍遮其中段。
        return masked if re.search(_PREVIEW, masked) else mask_value(text, key)
    auth = re.fullmatch(r"(Bearer|Basic)(\s+)(.+)", text, re.I)
    if auth:
        return auth[1] + auth[2] + mask_value(auth[3], key)
    return mask_value(value, key)


def _mask_query(query, known):
    fields = [(key, _field_value(value, key, known) if sensitive_key(key) else mask_text(value, known))
              for key, value in parse_qsl(query, keep_blank_values=True)]
    return urlencode(fields, safe="*")


def _mask_url(text, known):
    # JDBC 可在标准 URL 前增加 jdbc:；不把它并入 host。
    prefix = "jdbc:" if text.lower().startswith("jdbc:") else ""
    try:
        parts = urlsplit(text[len(prefix):])
    except ValueError:
        # 非法 netloc 不应让查询凭据旁路；保留定位外壳，查询仍用同一逐值规则。
        safe = re.sub(r"(?<=:)[^/:@\s]+(?=@)", lambda m: mask_value(unquote(m[0])), text)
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
            info = user + ":" + quote(mask_value(unquote(password)), safe="*")
        else:
            info = quote(mask_value(unquote(info)), safe="*")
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
        if value and not _PREVIEW_RE.fullmatch(value):
            preview = mask_value(value, key)
            replacements[value] = preview
            for encode in (quote, quote_plus):
                replacements[encode(value, safe="")] = encode(preview, safe="*")
    if not replacements:
        return text
    # 单遍替换，防止较短秘密再次改写前一项生成的预览；现有预览也优先保留。
    patterns = []
    for value in sorted(replacements, key=len, reverse=True):
        token = re.escape(value)
        if len(value) < 8:
            token = r"(?<!\w)" + token + r"(?!\w)"
        # 字段名是定位结构，不能因刚好等于某个秘密而被改写。
        patterns.append(token + r"(?![\"']?\s*[:=])")
    pattern = re.compile("(" + _PREVIEW + ")|(" + "|".join(patterns) + ")")
    return pattern.sub(lambda m: m[0] if m[1] else replacements[m[0]], text)


def mask_text(text, known=()):
    """供已要求脱敏的日志/证据使用；known 是调用方已知的 (真实值, 字段名)。"""
    if text is None or text == "":
        return text
    text = str(text)
    if _PREVIEW_RE.fullmatch(text):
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
