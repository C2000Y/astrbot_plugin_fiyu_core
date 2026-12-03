"""Recover only adapter-provided addressing metadata, never guess identities from prose."""
from .media_ingress import QQ_OFFICIAL, field_value, is_bot_mention


def official_mentions(platform, raw, self_id):
    """Return (bot, other IDs, all, metadata present). Unknown is not an @.

    botpy GroupMessage keeps raw_data on some versions. Its explicit is_you
    flag is authoritative; a missing flag with an unverifiable self_id isn't.
    """
    if platform not in QQ_OFFICIAL:
        return False, [], False, False
    bot, others, everyone, known = False, [], False, False
    for source in (raw, field_value(raw, "raw_data")):
        mentions = field_value(source, "mentions")
        if not isinstance(mentions, (list, tuple)):
            continue
        known = known or not mentions
        for item in mentions[:32]:
            ident = field_value(item, "id")
            if not isinstance(ident, (str, int)) or isinstance(ident, bool):
                continue
            ident = str(ident).strip()
            if not ident or len(ident) > 200:
                continue
            flag = field_value(item, "is_you")
            if flag is True or is_bot_mention(platform, ident, self_id):
                bot = True
                known = True
            elif ident == "all":
                everyone = True
                known = True
            elif flag is False or self_id not in ("", "qq_official", "unknown_selfid"):
                known = True
                if ident not in others:
                    others.append(ident)
    return bot, others[:12], everyone, known
