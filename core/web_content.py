"""Pure URL validation and response normalization; webpage text is untrusted data."""
from __future__ import annotations

import ipaddress
import re
from datetime import datetime, timezone
from urllib.parse import parse_qsl, unquote, urlencode, urlsplit, urlunsplit

from .util import clean, dump, unsafe_secret

BV = re.compile(r"BV[0-9A-Za-z]{10}")
URL = re.compile(r"https?://[^\s<>\"'，。；！？）】、]+", re.I)
TRACKING = {"spm_id_from", "spm", "vd_source", "share_source", "share_medium",
            "share_plat", "share_session_id", "share_tag", "unique_k", "timestamp",
            "buvid", "from", "from_source", "fbclid", "gclid", "igshid", "si",
            "ref_src", "ref_url", "source", "is_from_webapp", "sender_device"}
PRIVATE_SUFFIXES = (".local", ".localhost", ".internal", ".lan", ".home",
                    ".invalid", ".test", ".onion", ".example", ".localdomain")
PRIVATE_QUERY = re.compile(
    r"(?i)(?:token|secret|pass(?:word|wd)?|auth|session|signature|credential|"
    r"cookie|api.?key|access.?key|openid|unionid|user.?id|email|phone|ticket|sig)"
)
BILI_HOSTS = {"bilibili.com", "www.bilibili.com", "m.bilibili.com", "t.bilibili.com"}
CDN_HOSTS = {"i0.hdslb.com", "i1.hdslb.com", "i2.hdslb.com"}
MD_IMAGE = re.compile(r"!\[(?:[^\]\n]|\](?!\())*\]\((https?://[^\s)]+)\)", re.I)
MD_LINK = re.compile(r"\[([^\]\n]+)\]\([^\n)]*\)")
BILI_DATE = re.compile(r"\d{4}(?:年\d{1,2}月\d{1,2}日|-\d{2}-\d{2})(?:[ T]\d{1,2}:\d{2}(?::\d{2})?)?")
REDDIT_AGE = re.compile(r"(?i)^(?:Edited\s+)?(?:\d+\s*(?:s|m|h|d|w|mo|y|sec|min|hr|day|week|month|year)s?\s+ago|just now)$")
BLOCKED_PAGE = re.compile(r"(?i)^(?:access denied|forbidden|verify (?:that )?you are human|"
    r"just a moment[\s.!…]*|checking your browser|you've been blocked|captcha|"
    r"sign in to continue|login required|request blocked|请求被拦截|访问受限|安全验证|"
    r"请完成安全验证|页面不存在|内容不存在|视频已删除|404 not found|403 forbidden)[\s.!…]*$")


def _parsed(value):
    """Never accept userinfo, non-default ports, IP literals, ambiguous hostnames, or secrets."""
    if not isinstance(value, str) or not 1 <= len(value) <= 2048:
        return None
    value = value.strip()
    decoded = unquote(value)
    if any(ord(c) < 32 or ord(c) == 127 for c in decoded) or "\\" in decoded:
        return None
    try:
        parts = urlsplit(value)
        host = (parts.hostname or "").lower().encode("idna").decode("ascii")
        if (parts.scheme.lower() not in ("http", "https") or parts.username is not None
                or parts.password is not None or parts.port not in
                (None, 443 if parts.scheme.lower()=="https" else 80)
                or "." not in host or host.endswith(PRIVATE_SUFFIXES)
                or len(host)>253 or not re.fullmatch(r"[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?", host)
                or any(not label or len(label)>63 or label.startswith("-") or label.endswith("-")
                       for label in host.split("."))
                or not re.search(r"[a-z]",host.split(".")[-1])):
            return None
        try:
            ipaddress.ip_address(host)
            return None
        except ValueError:
            pass
        return parts, host
    except (UnicodeError, ValueError):
        return None


def bili_link(value):
    if isinstance(value,str) and BV.fullmatch(value.strip()):
        return "https://www.bilibili.com/video/"+value.strip()+"/", "bili_video"
    parsed = _parsed(value)
    if not parsed:
        return None
    p, host = parsed
    path = p.path.rstrip("/")
    if host == "b23.tv" and re.fullmatch(r"/[A-Za-z0-9]{3,20}", path):
        return "https://b23.tv"+path, "bili_short"
    if host not in BILI_HOSTS:
        return None
    if match := re.fullmatch(r"/(?:(?:zh-Hans|zh-Hant|en)/)?video/(BV[0-9A-Za-z]{10})", path):
        return "https://www.bilibili.com/video/"+match[1]+"/", "bili_video"
    if match := re.fullmatch(r"/(?:opus/)?([1-9]\d{5,23})", path):
        if host == "t.bilibili.com" or path.startswith("/opus/"):
            return "https://www.bilibili.com/opus/"+match[1], "bili_opus"
    if match := re.fullmatch(r"/read/(cv[1-9]\d{0,15})", path):
        return "https://www.bilibili.com/read/"+match[1], "bili_article"
    return None


def public_url(value):
    """Canonical share URL. Drop tracking and fragments; reject credential-bearing URLs.

    Bilibili content IDs are allowed only in the exact supported public paths,
    never arbitrary identifiers copied from a private conversation.
    """
    if not isinstance(value,str):
        return ""
    value = value.strip().rstrip(".,;!?)）】")
    if BV.fullmatch(value):
        return bili_link(value)[0]
    parsed = _parsed(value)
    if not parsed:
        return ""
    p, host = parsed
    try:
        pairs = parse_qsl(p.query, keep_blank_values=True, max_num_fields=40)
    except ValueError:
        return ""
    kept = []
    for k,v in pairs:
        folded=k.casefold()
        if folded in TRACKING or folded.startswith("utm_"):
            continue
        if PRIVATE_QUERY.search(k) or unsafe_secret(v) or len(k)>80 or len(v)>240:
            return ""
        kept.append((k,v))
    if bili := bili_link(value):
        return bili[0]
    if host in BILI_HOSTS or host.endswith(".bilibili.com") or host == "b23.tv":
        return ""  # Unsupported B station endpoints, not arbitrary API calls.
    if unsafe_secret(unquote(p.path)) or re.search(r"(?i)/(?:oauth|login|signin|logout|admin|password|reset-password|internal)(?:/|$)",p.path):
        return ""
    if host=="redd.it" or host=="reddit.com" or host.endswith(".reddit.com"):
        host = "www.reddit.com" if host in ("reddit.com","old.reddit.com","new.reddit.com","m.reddit.com") else host
    return urlunsplit((p.scheme.lower(),host,p.path or "/",urlencode(kept),""))


def kind_for(url):
    if bili := bili_link(url):
        return bili[1]
    host = urlsplit(url).hostname or ""
    return "reddit" if host in ("reddit.com","redd.it") or host.endswith(".reddit.com") else "web"


def returned_url(value,requested):
    safe=public_url(value)
    if safe:
        return safe
    # Some providers report transient parameters after fetching an otherwise
    # public Reddit post. Never keep, submit or reuse those parameters. Only
    # accept a returned body when its query-free URL is the exact known post.
    parsed=_parsed(value)
    if parsed and kind_for(requested)=="reddit":
        p,host=parsed
        if re.fullmatch(r"/r/[^/]+/comments/[a-z0-9]+(?:/[^/]+)?/?",p.path,re.I):
            clean_url=public_url(urlunsplit((p.scheme,host,p.path,"","")))
            if clean_url==requested:
                return requested
    return ""


def links_from_text(text, limit=8):
    if not isinstance(text,str):
        return []
    text=text[:16000]
    # Do not extract a BV sub-string from a rejected URL with credentials.
    spans=list(URL.finditer(text))
    out=[public_url(m.group()) for m in spans[:32]]
    remaining=URL.sub(" ",text)
    out.extend(public_url(m.group()) for m in re.finditer(r"(?<![A-Za-z0-9])BV[0-9A-Za-z]{10}(?![A-Za-z0-9])",remaining))
    return list(dict.fromkeys(s for s in out if s))[:limit]


def card_links(component):
    """Read only actual adapter-supplied known share/url fields, never quoted/raw IDs."""
    if type(component).__name__ not in ("Share","Json","JSON"):
        return []
    import json
    out=[]
    if type(component).__name__ == "Share":
        out.extend(links_from_text(getattr(component,"url","")))
    else:
        raw=getattr(component,"data",None)
        if isinstance(raw,str) and len(raw)<=32000:
            try:
                raw=json.loads(raw)
            except ValueError:
                raw=None
        # Common QQ rich card formats. Do not recurse into arbitrary message data.
        if isinstance(raw,dict):
            sources=[raw]
            meta=raw.get("meta")
            if isinstance(meta,dict):
                sources.extend(o for k,o in meta.items() if k in ("detail_1","news","video","detail","share") and isinstance(o,dict))
            for item in sources:
                for field in ("url","jumpUrl","qqdocurl","webpageUrl","shareUrl"):
                    out.extend(links_from_text(item.get(field,"")))
    return list(dict.fromkeys(out))[:4]


def image_url(value):
    """Only public Bilibili CDN raster paths; no external, SVG or arbitrary query images."""
    parsed = _parsed(value)
    if not parsed:
        return ""
    p,host=parsed
    if host not in CDN_HOSTS or p.query or p.fragment or not re.fullmatch(
            r"/bfs/(?:new_dyn|archive)/[0-9A-Za-z_-]{8,180}\.(?:jpg|jpeg|png|webp)(?:@[0-9A-Za-z_.!_-]+)?",
            p.path,re.I):
        return ""
    # The original public image, not an arbitrary transformed CDN request.
    return "https://"+host+p.path.split("@",1)[0]


def plain(value, cap=2000):
    if not isinstance(value,str):
        return ""
    value=MD_IMAGE.sub("",value)
    value=MD_LINK.sub(r"\1",value)
    value=re.sub(r"(?i)<(?:https?://|data:)[^>]*>","",value)
    value=re.sub(r"<[^>\n]{1,200}>","",value)
    value=re.sub(r"\n[ \t]*\n(?:[ \t]*\n)+","\n\n",value)
    return clean(value.replace(r"\_","_"),cap)


def _number(value):
    return value if type(value) in (int,float) and 0<=value<=10**14 else None


def _date(value):
    if type(value) is int and 0<value<4102444800:
        return datetime.fromtimestamp(value, timezone.utc).isoformat(timespec="seconds")
    return plain(value,80)


def _list(value):
    return value if isinstance(value,list) else []


def _obj(value):
    return value if isinstance(value,dict) else {}


def cost_fields(provider, payload):
    data=_obj(payload)
    if provider=="firecrawl":
        return _number(data.get("creditsUsed",_obj(_obj(data.get("data")).get("metadata")).get("creditsUsed"))), "credits"
    if provider=="tavily":
        return _number(_obj(data.get("usage")).get("credits")), "credits"
    if provider=="exa":
        return _number(_obj(data.get("costDollars")).get("total")), "USD"
    return None, ""


def normalize_search(provider, payload, limit, *, reddit=False):
    data=_obj(payload)
    if provider=="firecrawl":
        rows=_list(_obj(data.get("data")).get("web")) if data.get("success") else []
    elif provider=="baidu":
        rows=_list(data.get("references"))
    else:
        rows=_list(data.get("results"))
    results=[]; seen=set()
    for row in rows[:50]:
        row=_obj(row)
        url=public_url(row.get("url"))
        title=plain(row.get("title"),240)
        text=plain(row.get("snippet") or row.get("description") or row.get("content")
                   or "\n".join(s for s in _list(row.get("highlights")) if isinstance(s,str)),900)
        if (not url or url in seen or not title or not text or BLOCKED_PAGE.fullmatch(title)
                or (reddit and kind_for(url)!="reddit")):
            continue
        seen.add(url)
        rating={"title":title,"url":url,"snippet":text,"provider":provider}
        date=_date(row.get("date") or row.get("publishedDate") or row.get("published_date"))
        if date:
            rating["published_at"]=date
        results.append(rating)
        if len(results)>=limit:
            break
    return results


def _lines(text):
    return [s.strip() for s in text[:180000].splitlines() if s.strip()]


def _clean_lines(lines, cap):
    return plain("\n".join(lines),cap)


def _remove_reddit_ads(lines):
    """Only remove marked sponsored blocks, not opinions mentioning ads."""
    kept=[]; i=0
    while i<len(lines):
        s=lines[i]
        if s.casefold() in ("ad","promoted","sponsored") and kept:
            # The immediately preceding line (and optional dot) is the advertiser display name.
            if kept[-1] in ("•","·"):
                kept.pop()
            if kept:
                kept.pop()
            i+=1
            for j in range(i,min(len(lines),i+12)):
                if j+1<len(lines) and REDDIT_AGE.fullmatch(lines[j+1]):
                    i=j
                    break
                if re.fullmatch(r"(?:https?://)?[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}(?:/[^ ]*)?",lines[j]):
                    i=j+1
                    break
            else:
                # No reliable block boundary: skip only the short marked promo.
                i=min(i+1,len(lines))
            continue
        if s not in ("•","·","Best","Top","New","Controversial","Old","Q&A",
                     "Open comment sort options","Share","Reply","Award","Log In","Join",
                     "Sort by:","Add a Comment","More posts you may like"):
            kept.append(s)
        i+=1
    return kept


def reddit_page(text, title, date, max_body, max_comments):
    lines=_remove_reddit_ads(_lines(text))
    boundary=next((i for i,s in enumerate(lines)
                   if re.fullmatch(r"(?i)#{0,3}\s*(?:Comments Section|Comments|All Comments)(?:\s*\(\d+\))?",s)),len(lines))
    head=lines[:boundary]
    heading=next((i for i,s in enumerate(head) if s.startswith("# ")),None)
    author=next((plain(s,80) for s in head if re.fullmatch(r"u/[\w\\-]+",s)), "")
    if not date:
        date=next((s for s in head if REDDIT_AGE.fullmatch(s)),"")
    body=head[heading+1:] if heading is not None else [
        s for s in head if not re.fullmatch(r"[ru]/[\w\\-]+",s) and not REDDIT_AGE.fullmatch(s)]
    comments=[]; current=None
    for i,s in enumerate(lines[boundary+1:],boundary+1):
        if re.fullmatch(r"(?:u/)?[\w\\-]{2,80}",s) and i+1<len(lines) and REDDIT_AGE.fullmatch(lines[i+1]):
            current={"author":plain(s,80),"published_at":lines[i+1],"text":""}
            comments.append(current)
            continue
        if current is not None and not REDDIT_AGE.fullmatch(s) and len(current["text"])<1200:
            current["text"]+=("\n" if current["text"] else "")+s
    comments=[{**c,"text":plain(c["text"],1200)} for c in comments if plain(c["text"],1200)][:max_comments]
    body= _clean_lines(body,max_body)
    result={"title":plain(head[heading][2:],240) if heading is not None else title,
            "author":author,"published_at":date,"body":body,
            "comments":comments,"comment_order":"页面可见顺序，父子关系未核实",
            "comments_complete":False}
    if body and len(body)<100 and any(re.fullmatch(r"(?:https?://)?[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}(?:/\S*)?",s) for s in body.splitlines()):
        result["link_post"]=True
        result["post_note"]="页面仅显示链接/简短说明，不等于已读链接指向的文章正文。"
    if boundary<len(lines) and not comments and max_comments:
        result["comment_excerpt"]=_clean_lines(lines[boundary+1:],min(1400,max_body))
    return result


def _comment_boundary(lines):
    return next((i for i,s in enumerate(lines) if re.fullmatch(r"#{0,3}\s*评论(?:\s*\d+)?",s)),len(lines))


def _bili_comments(lines,max_comments):
    pinned=""; comments=[]; current=[]; started=False; pin=False
    def flush():
        nonlocal pinned,current,pin
        s=_clean_lines(current,1400)
        if s and pin and not pinned:
            pinned=s
        elif s:
            comments.append({"text":s})
        current=[];pin=False
    for s in lines:
        if re.search(r"登录后查看|请输入内容|没有更多评论|相关推荐|推荐视频|^请先登录|^顶部",s):
            break
        if "/bfs/face/" in s:
            flush();started=True
            continue
        if s.strip("_* ")=="置顶":
            flush();pin=True;started=True
            continue
        if (not started or s=="赞与转发" or s=="UP主觉得很赞"
                or re.match(r"^共\d+条回复",s)
                or s.startswith("![") and not plain(s)
                or "/bfs/garb/" in s or "/bfs/seed/" in s
                or (s.startswith("[") and "space.bilibili.com" in s and not s.startswith("[@"))
                or s in ("\\","\\\\") or s.isdecimal()):
            continue
        current.append(s)
    flush()
    return pinned,comments[:max_comments]


def _body_images(lines, *, article=False, cover=""):
    result=[];seen=set()
    candidates=[]
    if cover:
        candidates.append((cover,"cover"))
    for i,s in enumerate(lines):
        for match in MD_IMAGE.finditer(s):
            u=image_url(match[1])
            if u and "/bfs/new_dyn/" in u:
                candidates.append((u,"cover" if article and i==0 else "body"))
    for u,role in candidates:
        if u and u not in seen:
            result.append({"url":u,"role":role,"index":len(result)+1})
            seen.add(u)
    return result[:12]


def bili_page(text, metadata, url, max_body, max_comments):
    lines=_lines(text)
    raw_title=metadata.get("ogTitle") or metadata.get("og:title") or metadata.get("title") or ""
    title=plain(re.sub(r"(?:_哔哩哔哩|_游戏热门视频| - 哔哩哔哩|_bilibili)$","",str(raw_title)),240)
    author=plain(metadata.get("author"),120)
    date=_date(metadata.get("video:release_date"))
    kind=kind_for(url)
    result={"title":title,"author":author,"published_at":date,"body":"","comments":[],
            "comments_complete":False,"images":[],"media_seen":False}
    if kind=="bili_video":
        heading=next((s[2:] for s in lines if s.startswith("# ")),None)
        if heading:
            result["title"]=plain(heading,240)
        result["published_at"]=date or next((m[0] for s in lines[:70] if (m:=BILI_DATE.search(s))),"")
        # Use actual description, never player control, recommendation or AI translation UI.
        anchor=next((i for i,s in enumerate(lines) if s in ("稍后再看","暂无课程总结")),None)
        start=anchor+1 if anchor is not None else None
        end=start
        if start is not None:
            end=next((i for i in range(start,len(lines))
                      if "from_source=video_tag" in lines[i] or "/bfs/face/" in lines[i]
                      or lines[i] in ("简介","订阅合集","发消息","课程总结","评论")),start)
            if end==start:
                end=min(start+1,len(lines))
            desc=_clean_lines(lines[start:end],max_body)
            # TinyFetch's flattened tags after the description are not part of it.
            if anchor is not None and lines[anchor]=="暂无课程总结":
                desc=plain(lines[start] if start<len(lines) else "",max_body)
            result["body"]=desc
        if not result["body"]:
            desc=str(metadata.get("ogDescription") or metadata.get("description") or "")
            result["body"]=plain(re.split(r"[；;]已有|，相关视频[:：]|视频播放量|更多实用攻略",desc.removeprefix("简介："),maxsplit=1)[0],max_body)
        comment_start=_comment_boundary(lines)
        if end is not None:
            face=next((i for i in range(end,len(lines)) if "/bfs/face/" in lines[i]),len(lines))
            # Only use comment range confirmed by a pinned mark or login comment boundary.
            if any("置顶"==s.strip("_* ") or re.search(r"登录后查看\s*\d+\s*条评论",s)
                   for s in lines[face:]):
                comment_start=min(comment_start,face)
        pinned,comments=_bili_comments(lines[comment_start:],max_comments)
        result.update(pinned_comment=pinned,comments=comments,
            images=_body_images([],cover=image_url(metadata.get("ogImage") or metadata.get("og:image") or "")),
            note="仅网页元数据、简介与可见评论；未播放视频、未获取视频口播或字幕。")
        stats={}
        description=str(metadata.get("ogDescription") or "")
        for key,label in (("view","视频播放量"),("danmaku","弹幕量"),("like","点赞数"),
                          ("coin","投硬币枚数"),("favorite","收藏人数"),("share","转发人数")):
            if match:=re.search(label+r"\s*(\d+)",description):
                stats[key]=int(match[1])
        if stats:
            result["statistics"]=stats
        return result
    boundary=_comment_boundary(lines)
    head=lines[:boundary]
    article=kind=="bili_article" or any("本文为我原创" in s or re.fullmatch(r"cv\d+",s) for s in head)
    when=next((i for i,s in enumerate(head[:60]) if BILI_DATE.fullmatch(s)),None)
    footer=next((i for i,s in enumerate(head) if "本文为我原创" in s or re.fullmatch(r"cv\d+",s)
                 or s in ("分享至","微信扫一扫分享","投诉或建议")),len(head))
    bodylines=head[:footer]
    if when is not None:
        result["published_at"]=head[when]
        result["author"]=author or (plain(head[when-1],120) if when else "")
        leading=[plain(s,240) for s in head[:max(0,when-1)] if not s.startswith("![")]
        nav={"首页","番剧","直播","游戏中心","会员购","漫画","赛事","下载客户端","登录",
             "登录后你可以:","免费看高清视频","多端同步播放记录","发表弹幕/评论","热门番剧影视看不停",
             "立即登录","首次使用？","点我注册","大会员","消息","动态","收藏","历史","创作中心","投稿"}
        leading=[s for s in leading if s and s not in nav]
        if leading and article:
            result["title"]=leading[0].lstrip("# ")
        bodylines=head[when+1:footer]
        # On an image dynamic, the short body may be above the author/date row.
        if leading and not article:
            bodylines=[*leading[-4:],*bodylines]
    bodylines=[s for s in bodylines if "/bfs/garb/" not in s and "/h5/mall/" not in s
               and "/bfs/face/" not in s and s not in ("\\","\\\\","赞与转发","重新加载")
               and not re.fullmatch(r"\d{4,10}",s)]
    pinned,comments=_bili_comments(lines[boundary+1:],max_comments)
    result.update(kind="bili_article" if article else "bili_opus",
        body=_clean_lines(bodylines,max_body),images=_body_images(head[:footer],article=article),
        comments=comments,pinned_comment=pinned)
    return result


def native_bili(payload, url):
    data=_obj(_obj(payload).get("data"))
    expected=bili_link(url)
    if _obj(payload).get("code")!=0 or not expected or expected[1]!="bili_video" or data.get("bvid")!=url.rstrip("/").split("/")[-1]:
        return {}
    title=plain(data.get("title"),240)
    if not title:
        return {}
    stats={key:value for key in ("view","danmaku","reply","favorite","coin","share","like")
           if (value:=_number(_obj(data.get("stat")).get(key))) is not None}
    cover=image_url(data.get("pic") or "")
    result={"url":url,"kind":"bili_video","title":title,
        "author":plain(_obj(data.get("owner")).get("name"),120),
        "published_at":_date(data.get("pubdate")),"body":plain(data.get("desc"),6500),
        "statistics":stats,"duration_seconds":_number(data.get("duration")),
        "images":[{"url":cover,"role":"cover","index":1}] if cover else [],
        "comments":[], "comments_complete":False,"media_seen":False,
        "note":"B站公开基础信息。未读取评论正文、字幕或实际视频。"}
    pages=[]
    for p in _list(data.get("pages"))[:12]:
        if isinstance(p,dict):
            pages.append({"page":_number(p.get("page")),"title":plain(p.get("part"),160),
                          "duration_seconds":_number(p.get("duration"))})
    if len(pages)>1:
        result["parts"]=pages
    season=plain(_obj(data.get("ugc_season")).get("title"),160)
    if season:
        result["collection"]=season
    return result


def normalize_read(provider,payload,requested,max_body,max_comments):
    if provider=="bilibili":
        result=native_bili(payload,requested)
        if result:
            result["body"]=result["body"][:max_body]
            result["provider"]=provider
        return result
    d=_obj(payload); meta={}
    if provider=="firecrawl":
        row=_obj(d.get("data")) if d.get("success") else {}
        meta=_obj(row.get("metadata"))
        status=meta.get("statusCode")
        if type(status) is int and not 200<=status<300:
            return {}
        text=row.get("markdown")
        final=returned_url(meta.get("url") or meta.get("sourceURL") or requested,requested)
        returned=public_url(meta.get("sourceURL") or requested)
        # Never treat an automatically translated video as original Chinese content.
        raw_final=str(meta.get("url") or "")
        if kind_for(requested)=="bili_video" and "/en/video/" in raw_final:
            return {}
    else:
        row=next((r for r in _list(d.get("results")) if isinstance(r,dict)
                  and public_url(r.get("url"))==requested),None)
        if row is None:
            return {}
        text=row.get("text") or row.get("raw_content") or row.get("content")
        returned=public_url(row.get("url"))
        raw_final=str(row.get("final_url") or row.get("url") or "")
        final=returned_url(raw_final,requested)
        if kind_for(requested)=="bili_video" and "/en/video/" in raw_final:
            return {}
        meta={"title":row.get("title"),"author":row.get("author"),
              "description":row.get("description"),"video:release_date":row.get("published_date") or row.get("publishedDate")}
    if not isinstance(text,str) or not text.strip() or not final or returned!=requested:
        return {}
    kind=kind_for(final)
    requested_kind=kind_for(requested)
    if requested_kind.startswith("bili_") and (not kind.startswith("bili_")
            or requested_kind in ("bili_video","bili_opus") and final!=requested):
        return {}
    title=plain(meta.get("ogTitle") or meta.get("title"),240)
    leading=_lines(text)[:3]
    if BLOCKED_PAGE.fullmatch(title) or BLOCKED_PAGE.fullmatch(plain(text,120)) or (
            leading and BLOCKED_PAGE.fullmatch(leading[0].lstrip("# "))):
        return {}
    if kind.startswith("bili_"):
        result=bili_page(text,meta,final,max_body,max_comments)
    elif kind=="reddit":
        result=reddit_page(text,title,_date(meta.get("video:release_date")),max_body,max_comments)
    else:
        result={"title":title,"author":plain(meta.get("author"),120),
                "published_at":_date(meta.get("video:release_date")),
                "body":plain(text,max_body),"comments":[],"images":[]}
    result.update(url=final,provider=provider)
    result.setdefault("kind",kind)
    if len(result.get("body",""))>=max_body:
        result["body_truncated"]=True
    return result if result.get("body") or result.get("comments") or result.get("images") or result.get("pinned_comment") else {}


def missing_fields(page, mode):
    kind=page.get("kind","web")
    missing=[]
    if not page.get("title"):
        missing.append("title")
    if kind=="bili_video" and mode=="basic" and not page.get("body") and not page.get("statistics"):
        missing.append("description/statistics")
    if mode in ("body","full") and not (page.get("body") or (kind in ("bili_opus","bili_article") and page.get("images"))):
        missing.append("body")
    if mode in ("comments","full") and not (page.get("comments") or page.get("pinned_comment")):
        missing.append("comments")
    if mode=="images" or mode=="full" and kind in ("bili_opus","bili_article"):
        if not any(i.get("role")=="body" for i in page.get("images",[])):
            missing.append("body_images")
    return missing


def sufficient(page,mode):
    if not page or missing_fields(page,mode):
        return False
    if page.get("kind")=="web" and mode=="body":
        return len(page.get("body",""))>=80
    if page.get("kind")=="reddit" and mode=="body":
        return len(page.get("body",""))>=50 or bool(page.get("comments"))
    return True


def fit_web_payload(data, maximum):
    """Keep URLs, structured types and provenance; never slice through JSON."""
    import copy
    result=copy.deepcopy(data)
    if not isinstance(result,dict):
        return {"error":"公开网页返回格式错误"}
    if len(dump(result))<=maximum:
        return result
    result["truncated"]=True
    if isinstance(result.get("attempts"),list):
        # The live log retains the full route trace; the model needs the
        # usable source more than a long list of unconfigured providers.
        while len(dump(result))>maximum and len(result["attempts"])>2:
            result["attempts"].pop(0)
    page=result.get("page")
    if isinstance(page,dict):
        while len(dump(result))>maximum and len(page.get("comments",[]))>1:
            page["comments"].pop()
        while len(dump(result))>maximum and len(page.get("images",[]))>1:
            page["images"].pop()
        for key in ("body","comment_excerpt","pinned_comment"):
            if isinstance(page.get(key),str) and len(dump(result))>maximum:
                excess=len(dump(result))-maximum
                page[key]=page[key][:max(0,len(page[key])-excess-12)]
        for key in ("parts","statistics","note","images","comments"):
            if len(dump(result))>maximum:
                page.pop(key,None)
    rows=result.get("results")
    if isinstance(rows,list):
        while len(rows)>1 and len(dump(result))>maximum:
            rows.pop()
        if rows and len(dump(result))>maximum:
            rows[0]["snippet"]=rows[0].get("snippet","")[:max(0,len(rows[0].get("snippet",""))-(len(dump(result))-maximum)-12)]
    if isinstance(result.get("legacy_text"),str) and len(dump(result))>maximum:
        result["legacy_text"]=result["legacy_text"][:max(0,len(result["legacy_text"])-(len(dump(result))-maximum)-12)]
    if isinstance(result.get("observations"),list):
        while len(dump(result))>maximum and len(result["observations"])>1:
            result["observations"].pop()
    if len(dump(result))>maximum:
        return {"error":"网页结果超出工具结果预算，请缩小查询范围或提高预算","truncated":True}
    return result
