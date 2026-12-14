import re

_URL_QUERY = re.compile(r"(https?://[^\s?\"'<>]+)\?[^\s\"'<>]*")
_BEARER = re.compile(r"(?i)\bBearer\s+\S+")
_SECRET_PARAM = re.compile(r"(?i)\b(access_token|token|secret)(\s*[:=]\s*\"?)[^\s\"',&]+")


def sanitize_error(text: str) -> str:
    if not text:
        return text
    text = _URL_QUERY.sub(r"\1", text)
    text = _BEARER.sub("Bearer [masqué]", text)
    text = _SECRET_PARAM.sub(r"\1\2[masqué]", text)
    return text
