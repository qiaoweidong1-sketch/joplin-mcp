"""Exact identifier and time-bounded pattern search over reconstructed index chunks."""

import time
from itertools import groupby

import regex


def pattern_results(db, base, params, query, mode, limit, ocr_only, exclude, case_sensitive):
    if len(query) > 512:
        raise ValueError("查询最多 512 个字符")
    pattern = query
    if mode == "exact":
        # SystemVerilog identifiers can contain $ and underscores. Chinese terms stay literal.
        word = r"[a-zA-Z0-9_$]"
        left = f"(?<!{word})" if regex.fullmatch(word, query[0]) else ""
        right = f"(?!{word})" if regex.fullmatch(word, query[-1]) else ""
        pattern = left + regex.escape(query) + right
    try:
        compiled = regex.compile(pattern, 0 if case_sensitive else regex.IGNORECASE)
    except (regex.error, OverflowError, RecursionError) as exc:
        raise ValueError("无效的正则表达式") from exc
    deadline = time.monotonic() + 5

    def match(text):
        budget = deadline - time.monotonic()
        if budget <= 0:
            raise ValueError("检索超时，请缩小范围")
        try:
            return compiled.search(text, timeout=min(0.05, budget))
        except TimeoutError:
            raise ValueError("正则匹配超时，请简化表达式") from None

    results = []
    found = set()
    sql = (
        "select p.doc,p.src,p.pos,p.txt,d.folder,d.title,d.stamp"
        + base
        + " order by p.doc,p.src,p.pos"
    )
    for (nid, src), batch in groupby(db.execute(sql, params), key=lambda r: (r["doc"], r["src"])):
        if nid == exclude or nid in found:
            continue
        r = next(batch)
        chunks = [r["txt"]]
        end = r["pos"] + len(r["txt"])
        for chunk in batch:
            chunks.append(chunk["txt"][max(0, end - chunk["pos"]) :])
            end = chunk["pos"] + len(chunk["txt"])
        text = "".join(chunks)
        hit = match(text)
        if not hit and not ocr_only and src == "body":
            text = r["title"]
            hit = match(text)
            src = "title"
        if not hit:
            continue
        start = max(0, hit.start() - 80)
        results.append(
            dict(
                id=nid,
                title=r["title"],
                folder=r["folder"],
                updated_time=r["stamp"],
                source=src,
                offset=start,
                match_offset=hit.start(),
                snippet=text[start : start + 320],
                score=1.0,
            )
        )
        found.add(nid)
        if len(results) >= limit:
            break
    return results
