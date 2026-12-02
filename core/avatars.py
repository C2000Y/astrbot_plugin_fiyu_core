"""Optional adapter-provided, public platform avatar references.

Never construct an avatar URL from a QQ OpenID or send identifiers to a
third-party lookup service. Only known platform CDN references are accepted.
"""
from urllib.parse import urlsplit, parse_qs
import re

from .util import ident, dump


def avatar_key(platform,platform_id,uid):
    return "avatar:"+ident(dump([platform,platform_id,uid]),32)


def verified_avatar(platform,value):
    if platform not in ("qq_official","qq_official_webhook","aiocqhttp","weixin_oc"):
        return ""
    if not isinstance(value,str) or not 1<=len(value)<=800 or any(c.isspace() for c in value):
        return ""
    try:
        u=urlsplit(value)
        host=(u.hostname or "").lower()
        if (u.scheme!="https" or u.port not in (None,443) or u.username or u.password or u.fragment
                or not (host=="qlogo.cn" or host.endswith(".qlogo.cn"))
                or not re.fullmatch(r"[A-Za-z0-9._/-]{1,640}",u.path)):
            return ""
        # Only ordinary public avatar-sizing/identity parameters, never
        # signed credential URLs.
        for key,vals in parse_qs(u.query,keep_blank_values=True).items():
            if key not in ("b","nk","s","qq","uin","sz") or len(vals)!=1 or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}",vals[0]):
                return ""
        return value
    except (ValueError,TypeError):
        return ""
