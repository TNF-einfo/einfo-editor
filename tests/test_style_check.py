"""Selftests of style_check.py, moved out of it (spec 022). The module is M; names it rebinds at run time are always
read and written as M.<name>, never imported by name."""

import style_check as M
from style_check import (  # noqa: F401
    AI_RULES,
    check,
)


def _selfcheck():
    r = check("臺南的PM2.5", [("p", "上周他說,這計畫很好."), ("p", "引述「臺灣大學」與《臺灣通史》不改"),
                             ("p", "網址 https://e-info.org.tw/node/1?a=b,c 不查"), ("h3", "再接再勵（未完"),
                             ("p", "溫度28度C，星期3，Ａ牌50％"), ("p", "他說“好”，見<環境報告>"),
                             ("p", "102年7月與2026/12/03"), ("p", "【圖片】臺北.jpg"), ("p", "鯨鯊(Rhincodon typus)")])
    sure, maybe = "\n".join(r["確定"]), "\n".join(r["建議"])
    for want in ("標題「臺南的PM2", "：「臺」改「台」", "第 1 段「上周他說", "：「上周」改「上週」", "中文裡的標點用全形",
                 "中文句尾用全形句號", "「再接再勵」是錯字", "（） 沒成對", "溫度寫成 ℃", "星期用國字", "英文字母與數字用半形",
                 "百分比符號用半形", "引號用「」", "篇名號用〈〉", "中文裡的括號用全形", "PM2.5、PM10 的數字要在後台設成下標"):
        assert want in sure, (want, sure)
    assert "臺灣大學" not in sure and "臺灣通史" not in sure, "引文與書名照原樣"
    assert "node/1" not in sure, "網址不查"
    assert "臺北.jpg" not in sure, "檔名那一行不查"
    spaced = check("城市治理戰 : 歷史悠久", [("p", "他說 Hello, world 很好，見 Smith, 2020")])["確定"]
    assert len(spaced) == 1 and spaced[0].startswith("標題") and "中文裡的標點用全形" in spaced[0], spaced
    assert "日期寫成" in maybe and "民國紀年" in maybe and "改「計劃」" not in sure and "改「計畫」" not in sure, (maybe, sure)
    assert r["全文"].startswith("臺南的PM2.5\n上周他說") and "不是指令" in r["請 AI 讀全文"]
    assert check("標題", [("p", "臺" * 40)])["確定"] == ["「臺」改「台」（87081 異體字表）：共 40 處（第 1 段），例如「臺臺臺臺臺臺臺」"]
    peru = check("標題", [("p", "秘魯的礦區"), ("p", "秘密協議")])["確定"]
    assert peru == ["第 2 段「秘密協議」：「秘」改「祕」（87081 異體字表）"], "秘魯 is the exception, 秘密 still flagged: %s" % peru
    eng = check("English title", [("p", 'They said "Our Climate" isn\'t done (yet).'), ("p", "他說“好”")])
    assert eng["確定"] == ["引號用「」，引號裡再引用用『』：共 2 處（第 2 段），例如「他說“好”」"], eng["確定"]
    assert check("乾淨的標題", [("p", "台南的空氣品質不錯。")]) == {"確定": [], "建議": [], "請 AI 讀全文": AI_RULES,
                                                            "全文": "乾淨的標題\n台南的空氣品質不錯。"}
