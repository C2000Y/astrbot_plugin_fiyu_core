"""Explicit read-only balance accounts. No provider enumeration or LLM tools.

Configuration contains references, never management secrets. All requests are
bounded HTTPS GETs to a configured public service; proxy redirects, ambient
credentials and cross-origin Provider credential use are prohibited.
"""
from __future__ import annotations

import asyncio
import hashlib
import ipaddress
import json
import math
import os
import re
import socket
from urllib.parse import urlsplit, urlunsplit

import aiohttp

from .telemetry import BalanceCheckError
from .util import clean, dump, now, parse_time, stamp, unsafe_secret


MAX_BODY = 128 * 1024
MAX_ACCOUNTS = 16
ACCOUNT_DEFAULTS = {
    "id":"","name":"","enabled":False,"provider":"","endpoint":"",
    "parser":"json","auth":"provider","secret_ref":"","value_path":"",
    "subtract_path":"","multiplier":1.0,"unit":"CNY","kind":"balance",
    "interval_minutes":30,"threshold":5.0,"target_umo":"","mention_id":"","remind_hours":12,
}


class BillingError(ValueError):
    """Controlled public reason. No raw exception, body, URL or headers."""


def _path_tokens(path):
    if not isinstance(path,str) or len(path)>240:
        raise BillingError("余额 JSON 路径无效")
    path = path.strip()
    if path.startswith("$."):
        path = path[2:]
    elif path.startswith("$["):
        path = path[1:]
    if not path:
        raise BillingError("请填写余额 JSON 路径")
    tokens=[]
    rest=path
    first=True
    while rest:
        key = re.match(r"[A-Za-z_][A-Za-z0-9_-]{0,63}",rest) if first else re.match(r"\.([A-Za-z_][A-Za-z0-9_-]{0,63})",rest)
        idx = re.match(r"\[(\d{1,3})\]",rest)
        if key:
            tokens.append(key.group(0) if first else key.group(1));rest=rest[key.end():]
        elif idx:
            tokens.append(int(idx.group(1)));rest=rest[idx.end():]
        else:
            raise BillingError("余额 JSON 路径无效")
        first=False
        if len(tokens)>12:
            raise BillingError("余额 JSON 路径过深")
    return tokens


def _url(value, *, relative=False):
    if not isinstance(value,str) or len(value)>500 or any(c.isspace() or ord(c)<32 for c in value) or "\\" in value:
        raise BillingError("余额查询地址无效")
    try:
        u=urlsplit(value)
        if relative and not u.scheme and not u.netloc and value.startswith("/") and not value.startswith("//"):
            if u.query or u.fragment or "%" in u.path:
                raise ValueError
            return u
        host=u.hostname or ""
        if (u.scheme!="https" or not host or u.username or u.password or
                u.port not in (None,443) or u.fragment or u.query or "%" in u.path
                or host.endswith(".") or not re.fullmatch(r"[A-Za-z0-9.:-]+",host)):
            raise ValueError
        try:
            address=ipaddress.ip_address(host)
        except ValueError:
            if "." not in host or host.lower().endswith((".local",".localhost",".internal",".lan",".home",".test")):
                raise ValueError
        else:
            if not address.is_global or address.is_multicast or address.is_reserved:
                raise ValueError
        return u
    except (ValueError, UnicodeError):
        raise BillingError("余额查询需要无凭据、无参数的公开 HTTPS 地址（443端口）") from None


def _origin(u):
    return u.scheme, u.hostname.lower(), u.port or 443


def validate_account(raw):
    if not isinstance(raw,dict) or set(raw)-set(ACCOUNT_DEFAULTS):
        raise BillingError("余额账户字段无效")
    row={**ACCOUNT_DEFAULTS,**raw}
    for key in ("id","name","provider","endpoint","parser","auth","secret_ref","value_path",
                "subtract_path","unit","kind","target_umo","mention_id"):
        if not isinstance(row[key],str) or len(row[key])>500:
            raise BillingError("余额账户字段类型或长度无效")
        row[key]=row[key].strip()
    if (not re.fullmatch(r"[A-Za-z0-9_-]{1,64}",row["id"]) or not row["name"] or
            len(row["name"])>60 or unsafe_secret(row["name"])):
        raise BillingError("余额账户标识或名称无效")
    if type(row["enabled"]) is not bool or row["auth"] not in ("provider","read_only_env") or row["parser"] not in ("json","deepseek"):
        raise BillingError("余额账户启用、认证或解析类型无效")
    if len(row["provider"])>160 or unsafe_secret(row["provider"]):
        raise BillingError("只能填写 Provider ID")
    if not row["provider"] and row["auth"]=="provider":
        raise BillingError("请选择余额查询 Provider")
    if row["auth"]=="read_only_env":
        if not re.fullmatch(r"FIYU_BALANCE_[A-Z0-9_]{1,64}",row["secret_ref"]):
            raise BillingError("独立只读凭据必须引用 FIYU_BALANCE_ 开头的服务器环境变量")
    else:
        row["secret_ref"]=""
    if unsafe_secret(row["endpoint"]):
        raise BillingError("余额地址不能包含凭据")
    endpoint=_url(row["endpoint"],relative=True)
    if not endpoint.netloc and not row["provider"]:
        raise BillingError("相对接口路径需要关联 Provider")
    if row["kind"] not in ("balance","key_quota","credits") or not re.fullmatch(r"[\w.%·/$\-]{1,20}",row["unit"]):
        raise BillingError("余额类别或单位无效")
    if row["parser"]=="deepseek":
        if (row["auth"]!="provider" or row["unit"] not in ("CNY","USD") or row["kind"]!="balance"
                or endpoint.path!="/user/balance" or endpoint.netloc and _origin(endpoint)!=("https","api.deepseek.com",443)):
            raise BillingError("DeepSeek 模板需要官方 Provider、/user/balance 及 CNY/USD")
        row.update(value_path="",subtract_path="",multiplier=1.0)
    else:
        _path_tokens(row["value_path"])
        if row["subtract_path"]:
            _path_tokens(row["subtract_path"])
    for key,low,high in (("interval_minutes",5,1440),("remind_hours",1,168)):
        if type(row[key]) is not int or not low<=row[key]<=high:
            raise BillingError("余额查询或提醒间隔超出范围")
    for key,low,high in (("threshold",0,1e12),("multiplier",1e-12,1e12)):
        if type(row[key]) not in (float,int) or not math.isfinite(row[key]) or not low<=row[key]<=high:
            raise BillingError("余额阈值或转换倍率无效")
    if len(row["target_umo"])>400 or len(row["mention_id"])>200:
        raise BillingError("余额提醒目标无效")
    return row


def validate_accounts(accounts):
    if not isinstance(accounts,list) or len(accounts)>MAX_ACCOUNTS:
        raise BillingError("余额账户最多16个")
    result=[validate_account(x) for x in accounts]
    if len({x["id"] for x in result})!=len(result):
        raise BillingError("余额账户标识重复")
    if len({x["name"].casefold() for x in result})!=len(result):
        raise BillingError("余额账户名称重复")
    return result


def legacy_account(b):
    return validate_account({
        "id":"legacy-deepseek","name":"DeepSeek","enabled":b["balance_enabled"],
        "provider":b["balance_provider"],"endpoint":"/user/balance","parser":"deepseek",
        "unit":b["balance_currency"],"threshold":b["balance_threshold"],
        "interval_minutes":b["balance_interval_minutes"],"target_umo":b["balance_target_umo"],
        "mention_id":b["balance_mention_id"],"remind_hours":b["balance_remind_hours"],
    })


def fingerprint(account):
    return hashlib.sha256(dump({k:account[k] for k in (
        "provider","endpoint","parser","auth","secret_ref","value_path","subtract_path","multiplier","unit","kind"
    )}).encode()).hexdigest()[:24]


def resolve_endpoint(account,base):
    endpoint=_url(account["endpoint"],relative=True)
    if not endpoint.netloc or account["auth"]=="provider":
        try:
            provider=_url(base)
        except BillingError:
            if account["parser"]=="deepseek":
                raise BalanceCheckError("endpoint") from None
            raise BillingError("所选 Provider 没有可用的公开 HTTPS API Base") from None
        if not endpoint.netloc:
            endpoint=_url(urlunsplit((provider.scheme,provider.netloc,endpoint.path,"","")))
        if account["auth"]=="provider" and _origin(endpoint)!=_origin(provider):
            raise BillingError("Provider 凭据只能用于同源余额接口")
    if account["parser"]=="deepseek" and (
            _origin(endpoint)!=("https","api.deepseek.com",443) or provider.path.rstrip("/") not in ("","/v1")):
        raise BalanceCheckError("endpoint")
    return endpoint.geturl()


class PublicResolver(aiohttp.abc.AbstractResolver):
    """Check the DNS answer actually used by the HTTP client, not an earlier lookup."""
    def __init__(self):
        self.inner=aiohttp.resolver.DefaultResolver()

    async def resolve(self,host,port=0,family=socket.AF_INET):
        result=await self.inner.resolve(host,port,family)
        for row in result:
            ip=ipaddress.ip_address(row["host"])
            if not ip.is_global or ip.is_multicast or ip.is_reserved:
                raise BillingError("余额接口解析到非公开网络，已拒绝")
        return result

    async def close(self):
        await self.inner.close()


def _number(value):
    if type(value) not in (int,float,str) or isinstance(value,str) and len(value)>64:
        raise BalanceCheckError("payload")
    try:
        value=float(value)
    except (ValueError,OverflowError,TypeError):
        raise BalanceCheckError("payload") from None
    if not math.isfinite(value) or abs(value)>1e18:
        raise BalanceCheckError("payload")
    return value


def _value(payload,path):
    try:
        for key in _path_tokens(path):
            if isinstance(key,int) and isinstance(payload,list) or isinstance(key,str) and isinstance(payload,dict):
                payload=payload[key]
            else:
                raise KeyError
        return _number(payload)
    except (KeyError,IndexError,TypeError):
        raise BalanceCheckError("payload") from None


def parse_amount(payload,account):
    if account["parser"]=="deepseek":
        if not isinstance(payload,dict) or not isinstance(payload.get("balance_infos"),list):
            raise BalanceCheckError("payload")
        for row in payload["balance_infos"]:
            if isinstance(row,dict) and row.get("currency")==account["unit"]:
                return {"amount":_number(row.get("total_balance")),"currency":account["unit"],
                        "available":payload.get("is_available") is not False}
        raise BalanceCheckError("currency")
    amount=_value(payload,account["value_path"])
    if account["subtract_path"]:
        amount-=_value(payload,account["subtract_path"])
    return {"amount":_number(amount*account["multiplier"]),"currency":account["unit"]}


async def request_balance(account,base,token,timeout=20):
    account=validate_account(account)
    url=resolve_endpoint(account,base)
    if account["auth"]=="read_only_env":
        token=os.environ.get(account["secret_ref"],"")
    if not isinstance(token,str) or not token or len(token)>4096 or any(ord(c)<32 for c in token):
        raise BalanceCheckError("key")
    resolver=PublicResolver()
    try:
        async with aiohttp.ClientSession(connector=aiohttp.TCPConnector(resolver=resolver),
                timeout=aiohttp.ClientTimeout(total=max(1,min(20,timeout)),connect=8),trust_env=False) as session:
            async with session.get(url,headers={"Authorization":"Bearer "+token,"Accept":"application/json"},
                                   allow_redirects=False) as response:
                if response.status!=200:
                    raise BalanceCheckError("http",response.status)
                body=bytearray()
                async for chunk in response.content.iter_chunked(8192):
                    if len(body)+len(chunk)>MAX_BODY:
                        raise BillingError("余额响应超过大小限制")
                    body.extend(chunk)
        try:
            payload=json.loads(body)
        except (ValueError,UnicodeError,RecursionError):
            raise BalanceCheckError("payload") from None
        return parse_amount(payload,account)
    finally:
        await resolver.close()


def public_reason(exc):
    return str(exc) if isinstance(exc,(BillingError,BalanceCheckError)) else type(exc).__name__
