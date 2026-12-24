"""Local, deterministic product routing. Unknown products use the general stores."""

import re
from typing import Literal

Category = Literal["general", "groceries", "diy", "books", "auto", "pharmacy", "all"]

GROCERY_ALIASES = {"groceries", "grocery", "food", "продукты"}
DIY_ALIASES = {"diy", "construction", "tools", "стройка", "стройматериалы", "инструменты", "ремонт"}
BOOKS_ALIASES = {"books", "book", "книги", "книжные", "книжный"}
AUTO_ALIASES = {"auto", "auto_parts", "autoparts", "parts", "авто", "автозапчасти", "запчасти"}
PHARMACY_ALIASES = {"pharmacy", "pharmacies", "apteka", "medicine", "аптеки", "аптека", "лекарства"}

CATEGORY_ALIASES: dict[str, Category] = {
    **dict.fromkeys(("general", "default", "общие", "общая", "общий", "обычные", "маркетплейсы"), "general"),
    **dict.fromkeys(GROCERY_ALIASES | {"еда", "продукты питания"}, "groceries"),
    **dict.fromkeys(DIY_ALIASES, "diy"),
    **dict.fromkeys(BOOKS_ALIASES | {"книга"}, "books"),
    **dict.fromkeys(AUTO_ALIASES | {"автотовары", "auto parts"}, "auto"),
    **dict.fromkeys(PHARMACY_ALIASES | {"лекарство", "медицина"}, "pharmacy"),
    **dict.fromkeys(("all", "все"), "all"),
}


def _terms(pattern: str) -> re.Pattern[str]:
    return re.compile(r"\b(?:" + pattern + r")\b", re.VERBOSE)


_MEDICINES = _terms("|".join("""
    нурофен ибупрофен парацетамол цитрамон аспирин дротаверин смекта энтеросгель полисорб мезим
    креон омез омепразол лоратадин цетиризин зиртек супрастин терафлю колдрекс ингавирин арбидол
    кагоцел мирамистин хлоргексидин бепантен пантенол вольтарен диклофенак кеторол найз нимесил
    спазмалгон пенталгин анальгин валидол корвалол глицин афобазол детримакс аквадетрим аквалор
    аквамарис снуп отривин називин тизин стрепсилс граммидин лизобакт гексорал ацц амбробене
    лазолван мукалтин ренни гевискон фосфалюгель лоперамид имодиум линекс аципол фенистил
    левомеколь банеоцин троксевазин детралекс кардиомагнил конкор бисопролол амоксиклав
    азитромицин сумамед флуконазол ацикловир зовиракс кетонал кетанов кеторолак ибуклин панадол
    эффералган анвимакс ринза виферон анаферон эргоферон цетрин кларитин зодак назонекс нафтизин
    синупрет риностоп фарингосепт амброксол беродуал пульмикорт маалокс алмагель фестал
    панкреатин бифиформ энтерол регидрон лактобактерин фурацилин левомицетин декспантенол
    nurofen ibuprofen paracetamol acetaminophen aspirin cetirizine loratadine omeprazole
""".split()))
_PHARMACY = _terms(r"""
    (?:аптек|лекарств|маз[ьи]|суспензи|ампул|пластыр|бинт|тонометр|глюкометр|небулайзер|ингалятор)\w*
    |(?:таблетк\w*|капсул(?:а|ы|у|е|ах|ами)?|сироп\w*)(?!\s+для\s+(?:стирки|посуды|посудомоечн\w*|кофе\w*))
    |(?:спрей\s+назальн|назальн\w*\s+спрей|капли\s+глазн|глазн\w*\s+капл|свеч\w*\s+ректальн)\w*
    |капли\s+в\s+нос|но[-\s]?шп[ауы]|тантум\s+верде|аква\s+марис
    |(?:нурофен|ибупрофен|парацетамол|аспирин|цитрамон)а
    |магн(?:е|ий)\s*[bвб]6|(?:витамин|vitamin)\s*(?:[dд]3|[cс])|(?:омега|omega)[-\s]?3
    |pharmacy|medicines?|capsules?|syrup|ointment|nasal\s+spray|eye\s+drops|inhaler|nebulizer
    |(?:chewable|effervescent|film[-\s]coated)\s+tablets?
""")
_DOSAGE = _terms(r"\d+\s*(?:мг|мкг|mg|mcg)")
_MEDICAL_CONTEXT = _terms(r"(?:витамин|антибиотик|обезболивающ|дозировк|препарат|бад)\w*|vitamins?|tablets?")

_AUTO = _terms(r"""
    \d{1,2}w[-\s]?\d{2}
    |(?:(?:моторн|трансмиссионн)\w*\s+масл|масл\w*\s+(?:моторн|трансмиссионн))\w*
    |тормозн\w*\s+(?:колодк|диск|жидкост)\w*|колодк\w*\s+(?:передн|задн|тормозн)\w*
    |(?:маслян|воздушн|салонн|топливн)\w*\s+фильтр\w*
    |фильтр\w*\s+(?:маслян|воздушн|салонн|топливн|акпп)\w*
    |свеч\w*\s+зажигания|шаров\w*\s+опор\w*|рулев\w*\s+наконечник\w*
    |ступичн\w*\s+подшипник\w*|(?:ремень|ролик)\s+грм|щетк\w*\s+стеклоочистител\w*
    |(?:антифриз|амортизатор|сайлентблок|автозапчаст|автоаккумулятор|незамерзайк|омывайк|шру[сз]|сцеплени)\w*
    |(?:motor|engine|transmission)\s+oil|(?:oil|fuel|cabin\s+air)\s+filters?|brake\s+(?:pads?|discs?|fluid)
    |spark\s+plugs?|antifreeze|timing\s+belt|auto\s+parts
""")
_AUTO_BRAND = _terms(r"""
    mahle|knecht|filtron|mann[-\s]filter|brembo|lemforder|kayaba|kyb|lukoil\s+genesis|shell\s+helix
    |mobil\s+1|idemitsu|kixx|ravenol|motul
""")
_PART_CONTEXT = _terms(r"(?:масл|фильтр|колодк|диск|запчаст|смазк)\w*|oil|filters?|brakes?|parts?")
_PART_NUMBER = _terms(r"(?:oc|mw|hu|wk|ox|lx|la|lak)\s*\d{2,5}[a-z]?")
_ELECTRONICS = _terms(r"""
    wanbo|keenetic|iphone|tp[-\s]?link|mikrotik|rtx|gtx|sony|samsung|xiaomi|asus|acer|dell|lenovo|apple
    |mercusys|benq|geforce|nvidia|radeon|amd|intel|(?:rtx|gtx)\d+|gaming
    |pc|cpu|gpu|ram|ssd|hdd|usb|wi[-\s]?fi|router|switch|monitor|laptop|computer|projector|smartphone
    |пк|(?:роутер|маршрутизатор|коммутатор|монитор|ноутбук|компьютер|видеокарт|проектор|смартфон|телефон)\w*
""")

_DIY = _terms(r"""
    (?:шуруповерт|перфоратор|болгарк|лобзик|бензопил|рубанок|фрезер|шлифмашин|гравер|гайковерт|дрел[ьи])\w*
    |ушм|(?:циркулярн|торцовочн|цепн)\w*\s+пил\w*|сварочн\w*\s+аппарат\w*
    |лазерн\w*\s+(?:уровен[ьи]|дальномер\w*)|строительн\w*\s+фен\w*|мойк\w*\s+высокого\s+давления
    |(?:нивелир|краскопульт|стремянк|гипсокартон|штукатурк|шпа[тк]левк|грунтовк|цемент|герметик)\w*
    |(?:плиточн\w*\s+кле[йя]|наливн\w*\s+пол|монтажн\w*\s+пен|полипропиленов\w*\s+труб)\w*
    |(?:саморез|дюбел|анкер|ламинат|линолеум|керамогранит|смесител|унитаз|полотенцесушител)\w*
    |радиатор\s+отопления|кабель\s+(?:ввг\w*|nym|пвс)|автоматическ\w*\s+выключател\w*
    |(?:дифавтомат|стройматериал|электроинструмент|отвертк|плоскогубц|молоток|пассатиж)\w*
    |гаечн\w*\s+ключ\w*|drill|screwdriver|angle\s+grinder|(?:circular|chain|miter)\s+saw
    |impact\s+(?:driver|wrench)|jigsaw|drywall|cement|tile\s+adhesive|power\s+tools?
""")
_DIY_BRAND = _terms(r"makita|dewalt|metabo|интерскол|зубр|вихрь|knauf|ceresit|вебер\s+ветонит")
_TOOL_CONTEXT = _terms(r"(?:инструмент|кле[йя]|смес[ьи]|краск|шлифовальн|диск|сверл|пил[аыу]|бур|бит[аы])\w*|tools?")
_TOOL_MODEL = _terms(r"[а-яa-z]{1,6}[-\s]?\d{2,5}[а-яa-z0-9]*|\d{2}\s*[вv]")

_BOOKS = _terms(r"""
    (?:книг|учебник|аудиокниг|комикс|энциклопеди|самоучител|издательств)\w*
    |манг(?:[аиуе]|ой)|сборник\s+стих\w*|рабоч\w*\s+тетрад\w*|словарь
    |(?:тверд|мягк)\w*\s+обложк\w*|isbn|роман(?=\s)
    |books?|textbooks?|audiobooks?|ebooks?|comics?|manga|novel|paperback|hardcover|dictionary
""")
_GROCERIES = _terms(r"""
    молок(?!оотсос)\w*|(?:кефир|творог|сметан|йогурт)\w*|сыр
    |(?:сливочн|подсолнечн|оливков)\w*\s+масл\w*|масл\w*\s+(?:сливочн|подсолнечн|оливков)\w*
    |яйц\w*\s+курин\w*|курин\w*\s+яйц\w*|десяток\s+яиц|хлеб|батон[аы]?|мука\s+пшеничн\w*
    |(?:сахар|гречк|гречнев|макарон|спагетти)\w*|рис\s+(?:круглоз|длинноз|басмати|пропарен)\w*
    |курин\w*\s+(?:грудк|филе|бедр)\w*|(?:говядин|свинин|фарш|колбас|сосиск|пельмен|семг|форел|креветк)\w*
    |(?:картофел|картошк|помидор|томат|огурц|яблок|банан|апельсин|мандарин|шоколад|печень|конфет)\w*
    |кофе\s+(?:в\s+зерн|молот|растворим)\w*|чай\s+(?:черн|зелен|пакетир)\w*
    |сок\s+(?:яблочн|апельсин|томатн)\w*|вода\s+(?:питьев|минеральн|газиров)\w*
    |продукты\s+питания|доставка\s+(?:еды|продуктов)
    |milk|kefir|yogh?urt|cheese|butter|olive\s+oil|bread|eggs|groceries|coffee\s+beans|pasta
""")


def classify_query(
    query: str | None, model: str | None = None, specifications: dict[str, str] | None = None,
) -> str:
    # compare_prices uses the same text for both fields. Count it once for short part numbers.
    fields = [query or ""]
    if model and model != query:
        fields.append(model)
    for key, value in (specifications or {}).items():
        fields.extend((key, value))
    text = " ".join(fields).casefold().replace("ё", "е").replace("_", " ").strip()
    if _MEDICINES.search(text) or _PHARMACY.search(text) or (
        _DOSAGE.search(text) and _MEDICAL_CONTEXT.search(text)
    ):
        return "pharmacy"
    if _AUTO.search(text):
        return "auto"
    # "Filter" in the brand MANN-FILTER is not independent evidence of a part.
    brand = _AUTO_BRAND.search(text)
    if brand and (_PART_CONTEXT.search(text, 0, brand.start()) or _PART_CONTEXT.search(text, brand.end())):
        return "auto"
    if len(text.split()) <= 3 and _PART_NUMBER.search(text) and not _ELECTRONICS.search(text):
        return "auto"
    if _DIY.search(text) or (
        _DIY_BRAND.search(text) and (_TOOL_CONTEXT.search(text) or _TOOL_MODEL.search(text))
    ):
        return "diy"
    if _BOOKS.search(text):
        return "books"
    if _GROCERIES.search(text):
        return "groceries"
    return "general"
