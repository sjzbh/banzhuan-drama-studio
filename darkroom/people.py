"""年龄带 / 性别词表：人物护栏、参考图种子、素材库匹配共用一套。

单独成模块是为了让 ``pipeline`` 和 ``gallery`` 都能引用，避免循环导入。
"""

from __future__ import annotations

import re
from typing import Any

AGE_BAND_WORDS: dict[str, tuple[str, ...]] = {
    "child": ("儿童", "小孩", "幼童", "男童", "女童", "男孩", "女孩", "孩童", "男娃", "女娃"),
    "teen": ("少女", "少年", "高中生", "初中生", "青少年"),
    "middle": ("中年",),
    "elder": ("老年", "老人", "老者", "老妇", "老汉", "老太太", "老先生"),
    "adult": ("成年", "青年", "大学生"),
}
AGE_BAND_LABELS = {
    "child": "儿童",
    "teen": "青少年",
    "adult": "青年",
    "middle": "中年",
    "elder": "老年",
}
MALE_WORDS = (
    "男主", "男性", "男生", "少年", "哥哥", "弟弟", "父亲", "爸爸", "老爷", "少爷",
    "男童", "男孩", "男娃", "男婴", "男青年", "男中年", "男老年",
)
FEMALE_WORDS = (
    "女主", "女性", "女生", "少女", "姐姐", "妹妹", "母亲", "妈妈", "小姐", "夫人",
    "女童", "女孩", "女娃", "女婴", "女青年", "女中年", "女老年",
)


def age_band_of(text: Any) -> str:
    """从一段文字里读年龄带：child / teen / adult / middle / elder / ""。

    先认词表（男童/少女/中年…），再认「二十岁」「18岁」这类直接写了年龄的。
    """
    value = str(text or "")
    for band, words in AGE_BAND_WORDS.items():
        if any(word in value for word in words):
            return band
    return band_for_age(age_in_text(value))


_CN_DIGITS = {"零": 0, "〇": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4,
              "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}
_CN_UNITS = {"十": 10, "百": 100}


def _cn_number(text: str) -> int:
    section = 0
    number = 0
    for char in text:
        if char in _CN_DIGITS:
            number = _CN_DIGITS[char]
        elif char in _CN_UNITS:
            unit = _CN_UNITS[char]
            if number == 0:
                number = 1
            section += number * unit
            number = 0
        else:
            return 0
    return section + number


def age_in_text(text: Any) -> int:
    """从文字里读一个年龄数字：支持「18岁 / 十八岁 / 二十三岁上下」。"""
    value = str(text or "")
    match = re.search(r"(\d{1,3})\s*岁", value)
    if match:
        try:
            return int(match.group(1))
        except ValueError:
            return 0
    match = re.search(r"([零〇一二两三四五六七八九十百]{1,4})\s*[岁歲]", value)
    if match:
        return _cn_number(match.group(1))
    return 0


def band_for_age(age: int) -> str:
    if age <= 0:
        return ""
    if age <= 12:
        return "child"
    if age <= 17:
        return "teen"
    if age <= 34:
        return "adult"
    if age <= 55:
        return "middle"
    return "elder"


def gender_of(text: Any) -> str:
    """从一段文字里读性别：male / female / ""（读不出就空，不猜）。"""
    value = str(text or "")
    male = any(word in value for word in MALE_WORDS)
    female = any(word in value for word in FEMALE_WORDS)
    if male and not female:
        return "male"
    if female and not male:
        return "female"
    return ""
