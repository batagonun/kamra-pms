"""Amounts in Arabic words for a printed bill (tafqit).

Egyptian and Gulf invoices state the total in words: "فقط ... لا غير".
The counted noun follows the usual invoice grammar: one and two take
their own forms, 3-10 the plural, 11-99 the singular accusative, and a
round hundred / thousand the singular genitive.
"""

from decimal import ROUND_HALF_UP, Decimal

ONES = ["", "واحد", "اثنان", "ثلاثة", "أربعة", "خمسة", "ستة", "سبعة",
        "ثمانية", "تسعة"]
TEENS = ["عشرة", "أحد عشر", "اثنا عشر", "ثلاثة عشر", "أربعة عشر",
         "خمسة عشر", "ستة عشر", "سبعة عشر", "ثمانية عشر", "تسعة عشر"]
TENS = ["", "", "عشرون", "ثلاثون", "أربعون", "خمسون", "ستون", "سبعون",
        "ثمانون", "تسعون"]
HUNDREDS = ["", "مائة", "مائتان", "ثلاثمائة", "أربعمائة", "خمسمائة",
            "ستمائة", "سبعمائة", "ثمانمائة", "تسعمائة"]
# (one, two, 3-10, 11+) for each power of a thousand
SCALES = [
	None,
	("ألف", "ألفان", "آلاف", "ألف"),
	("مليون", "مليونان", "ملايين", "مليون"),
	("مليار", "ملياران", "مليارات", "مليار"),
]
AND = " و"

# currency code -> (main forms, sub forms, sub units per main)
# forms: (one, two, plural 3-10, accusative 11-99, genitive after 100s)
CURRENCY_WORDS_AR = {
	"EGP": (("جنيه مصري", "جنيهان مصريان", "جنيهات مصرية", "جنيهًا مصريًا", "جنيه مصري"),
	        ("قرش", "قرشان", "قروش", "قرشًا", "قرش"), 100),
	"SAR": (("ريال سعودي", "ريالان سعوديان", "ريالات سعودية", "ريالًا سعوديًا", "ريال سعودي"),
	        ("هللة", "هللتان", "هللات", "هللة", "هللة"), 100),
	"AED": (("درهم إماراتي", "درهمان إماراتيان", "دراهم إماراتية", "درهمًا إماراتيًا", "درهم إماراتي"),
	        ("فلس", "فلسان", "فلوس", "فلسًا", "فلس"), 100),
	"USD": (("دولار أمريكي", "دولاران أمريكيان", "دولارات أمريكية", "دولارًا أمريكيًا", "دولار أمريكي"),
	        ("سنت", "سنتان", "سنتات", "سنتًا", "سنت"), 100),
}


def _under_thousand(n: int) -> str:
	parts = []
	h, rest = divmod(n, 100)
	if h:
		parts.append(HUNDREDS[h])
	if rest:
		if rest < 10:
			parts.append(ONES[rest])
		elif rest < 20:
			parts.append(TEENS[rest - 10])
		else:
			t, o = divmod(rest, 10)
			parts.append(f"{ONES[o]}{AND}{TENS[t]}" if o else TENS[t])
	return AND.join(parts)


def number_in_words(n: int) -> str:
	"""A whole number in Arabic words (masculine counting form)."""
	n = int(n)
	if n == 0:
		return "صفر"
	if n < 0:
		return "سالب " + number_in_words(-n)
	groups = []
	scale = 0
	while n:
		n, g = divmod(n, 1000)
		if g:
			if scale == 0:
				groups.append(_under_thousand(g))
			else:
				one, two, few, many = SCALES[scale]
				if g == 1:
					groups.append(one)
				elif g == 2:
					groups.append(two)
				elif 3 <= g <= 10:
					groups.append(f"{_under_thousand(g)} {few}")
				else:
					groups.append(f"{_under_thousand(g)} {many}")
		scale += 1
	return AND.join(reversed(groups))


def counted(n: int, forms) -> str:
	"""The number with its noun in the right form ("خمسة جنيهات")."""
	one, two, few, acc, gen = forms
	if n == 1:
		return f"{one} واحد"
	if n == 2:
		return two
	last = n % 100
	words = number_in_words(n)
	if 3 <= last <= 10:
		return f"{words} {few}"
	if 11 <= last <= 99:
		return f"{words} {acc}"
	return f"{words} {gen}"


def amount_in_words(amount, currency: str = "EGP") -> str:
	"""فقط خمسة آلاف وأربعة وخمسون جنيهًا مصريًا وستة وسبعون قرشًا لا غير"""
	main_forms, sub_forms, per = CURRENCY_WORDS_AR.get(
		(currency or "").upper(), CURRENCY_WORDS_AR["EGP"])
	value = Decimal(str(amount or 0)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
	sign = "سالب " if value < 0 else ""
	value = abs(value)
	main = int(value)
	sub = int((value - main) * per)
	parts = []
	if main:
		parts.append(counted(main, main_forms))
	if sub:
		parts.append(counted(sub, sub_forms))
	if not parts:
		parts.append(f"صفر {main_forms[4]}")
	return f"فقط {sign}{AND.join(parts)} لا غير"
