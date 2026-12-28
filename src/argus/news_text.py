"""Shared, deterministic text features for multilingual news.

Everything here is a pure function of the text. The vocabularies are small and
reviewed: they normalise spelling variants and the same name in English,
Chinese and Japanese so that independent publishers can be compared. This is
not a translator and it does not infer facts.
"""

from __future__ import annotations

import math
import re
import unicodedata
from dataclasses import dataclass
from functools import lru_cache


_SPACE_RE = re.compile(r"\s+")
_CJK = "\u3400-\u9fff\u3040-\u30ff\uac00-\ud7af"
_TOKEN_RE = re.compile(rf"\x01[a-z0-9:_-]+\x02|\d+(?:[.,]\d+)*%?|[a-z][a-z0-9]*|[{_CJK}]+")
_CJK_RE = re.compile(f"[{_CJK}]")
_HTML_RE = re.compile(r"<[^>]{1,300}>")

STOPWORDS = frozenset("""
a about above after again against all also am amid among an and any are as at away back be became because been before
being below between both but by came can cannot come could did do does doing down during each else ever even few for
from further get gets getting give go goes going got had has have having he her here hers him his how however i if in
into is it its just last latest least less let like look looks made make makes making many may me might more most much
must my near need needs new next no nor not now of off on one only onto or other our out over own per put rather re
same says say said saying see seen sees set she should since so some still such take takes than that the their them
then there these they this those through to today told too toward towards two under until up upon us use used very via
want wants was way we week weeks well were what when where whether which while who whom whose why will with within
without would year years yet you your month months day days monday tuesday wednesday thursday friday saturday sunday
january february march april june july august september october november december first second third three four five
six seven eight nine ten live video update updates exclusive analysis news report reports reported reportedly sources
source according people time times big top show shows showing key ahead amp quot nbsp mr mrs ms dr
""".split())
_CJK_STOP = frozenset((
    "表示", "发布", "关于", "相关", "记者", "消息", "最新", "今日", "日前", "将在", "以及", "进行", "召开", "公布", "报道",
    "一个", "我们", "他们", "可以", "这个", "没有", "已经", "成为", "其中", "对于", "目前", "通过", "について", "における",
    "に関", "する", "した", "して", "され", "れた", "ます", "です", "など", "から", "まで", "こと", "もの", "いて", "おけ",
    "ける", "関す", "つい",
))

# canonical id -> spellings. Latin spellings match whole words only.
_COUNTRIES: dict[str, str] = {
    "us": "united states|u.s.|u.s|usa|american|americans|america|washington|white house|美国|美國|米国|华盛顿|白宫|アメリカ",
    "cn": "china|chinese|beijing|china's|中国|中國|北京|中方|我国|国务院|公安部|证监会|发改委|工信部|财政部|商务部|教育部|卫健委|应急管理部|解放军|"
          "中美|中俄|中日|中欧|中印|台海|a股|上海|广东|深圳|广州|四川|成都|重庆|湖北|武汉|湖南|河南|河北|山东|山西|陕西|西安|江苏|浙江|杭州|安徽|福建|"
          "江西|云南|贵州|广西|海南|辽宁|吉林|黑龙江|内蒙古|宁夏|甘肃|青海|新疆|西藏|天津",
    "jp": "japan|japanese|tokyo|日本|东京|東京",
    "kr": "south korea|s.korea|s. korea|south korean|korean|seoul|韩国|韓国",
    "kp": "north korea|north korean|pyongyang|dprk|朝鲜|北朝鮮",
    "tw": "taiwan|taiwanese|taipei|台湾|臺灣",
    "hk": "hong kong|香港",
    "in": "india|indian|new delhi|delhi|印度|インド",
    "pk": "pakistan|pakistani|islamabad|巴基斯坦",
    "bd": "bangladesh|bangladeshi|dhaka|孟加拉国",
    "af": "afghanistan|afghan|kabul|taliban|阿富汗|塔利班",
    "ru": "russia|russian|russians|moscow|kremlin|俄罗斯|俄方|莫斯科|克里姆林宫|ロシア|俄军",
    "ua": "ukraine|ukrainian|ukrainians|kyiv|kiev|乌克兰|基辅|ウクライナ|乌军|乌方",
    "gb": "uk|u.k.|britain|british|united kingdom|england|english|london|英国|英國|伦敦|イギリス",
    "eu": "european union|eu|european commission|brussels|欧盟|歐盟|欧委会",
    "de": "germany|german|germans|berlin|德国|柏林|ドイツ",
    "fr": "france|french|paris|法国|巴黎|フランス",
    "it": "italy|italian|rome|意大利|罗马|イタリア",
    "es": "spain|spanish|madrid|西班牙",
    "pt": "portugal|portuguese|葡萄牙",
    "nl": "netherlands|dutch|荷兰",
    "be": "belgium|belgian|比利时",
    "pl": "poland|polish|warsaw|波兰",
    "hu": "hungary|hungarian|budapest|匈牙利",
    "ro": "romania|romanian|罗马尼亚",
    "cz": "czech|czechs|prague|捷克",
    "rs": "serbia|serbian|serbians|belgrade|塞尔维亚",
    "gr": "greece|greek|athens|希腊",
    "tr": "turkey|turkish|turkiye|ankara|土耳其",
    "ch": "switzerland|swiss|瑞士",
    "se": "sweden|swedish|瑞典", "no": "norway|norwegian|挪威", "fi": "finland|finnish|finland's|芬兰",
    "dk": "denmark|danish|丹麦", "ie": "ireland|irish|爱尔兰", "at": "austria|austrian|奥地利",
    "il": "israel|israeli|israelis|jerusalem|tel aviv|以色列|イスラエル",
    "ps": "palestinian|palestinians|palestine|gaza|gazans|west bank|巴勒斯坦|加沙|约旦河西岸|ガザ",
    "ir": "iran|iranian|iranians|tehran|伊朗|德黑兰|イラン",
    "iq": "iraq|iraqi|baghdad|伊拉克",
    "sy": "syria|syrian|damascus|叙利亚", "lb": "lebanon|lebanese|beirut|黎巴嫩",
    "ye": "yemen|yemeni|也门", "sa": "saudi|saudi arabia|riyadh|沙特",
    "ae": "uae|emirates|abu dhabi|dubai|阿联酋", "qa": "qatar|qatari|doha|卡塔尔", "eg": "egypt|egyptian|cairo|埃及",
    "sd": "sudan|sudanese|苏丹", "et": "ethiopia|ethiopian|埃塞俄比亚", "ng": "nigeria|nigerian|尼日利亚",
    "za": "south africa|south african|南非", "ke": "kenya|kenyan|肯尼亚", "cd": "congo|congolese|drc|刚果",
    "ma": "morocco|moroccan|摩洛哥", "so": "somalia|somali|索马里",
    "ca": "canada|canadian|ottawa|加拿大", "mx": "mexico|mexican|墨西哥", "br": "brazil|brazilian|brasilia|巴西",
    "ar": "argentina|argentine|阿根廷", "ve": "venezuela|venezuelan|caracas|委内瑞拉", "co": "colombia|colombian|哥伦比亚",
    "cl": "chile|chilean|智利", "pe": "peru|peruvian|秘鲁", "cu": "cuba|cuban|havana|古巴",
    "sg": "singapore|singaporean|singaporeans|新加坡", "my": "malaysia|malaysian|kuala lumpur|马来西亚",
    "id": "indonesia|indonesian|jakarta|印度尼西亚|印尼", "th": "thailand|thai|bangkok|泰国",
    "vn": "vietnam|vietnamese|hanoi|越南", "ph": "philippines|philippine|filipino|manila|菲律宾",
    "mm": "myanmar|缅甸", "np": "nepal|nepali|nepalese|尼泊尔", "lk": "sri lanka|斯里兰卡",
    "au": "australia|australian|aussie|canberra|澳大利亚|澳洲", "nz": "new zealand|新西兰",
    "bh": "bahrain|bahraini|巴林", "kw": "kuwait|kuwaiti|科威特", "om": "oman|omani|阿曼", "jo": "jordanian|amman|约旦王国",
    "ly": "libya|libyan|利比亚", "tn": "tunisia|tunisian|突尼斯", "dz": "algeria|algerian|阿尔及利亚", "gh": "ghana|ghanaian|加纳",
    "ug": "uganda|ugandan|乌干达", "rw": "rwanda|rwandan|卢旺达", "tz": "tanzania|坦桑尼亚", "zw": "zimbabwe|津巴布韦", "zm": "zambia|赞比亚",
    "sn": "senegal|senegalese|塞内加尔", "ml": "malian|马里", "ne": "nigerien|尼日尔", "ci": "ivory coast|科特迪瓦", "ss": "south sudan|南苏丹",
    "mz": "mozambique|莫桑比克", "ec": "ecuador|ecuadorian|厄瓜多尔", "bo": "bolivia|bolivian|玻利维亚", "py": "paraguay|巴拉圭",
    "uy": "uruguay|乌拉圭", "pa": "panama|巴拿马", "gt": "guatemala|guatemalan|危地马拉", "ht": "haiti|haitian|海地", "hn": "honduras|洪都拉斯",
    "by": "belarus|belarusian|白俄罗斯", "md": "moldova|moldovan|摩尔多瓦", "lt": "lithuania|lithuanian|立陶宛", "lv": "latvia|latvian|拉脱维亚",
    "ee": "estonia|estonian|爱沙尼亚", "bg": "bulgaria|bulgarian|保加利亚", "hr": "croatia|croatian|克罗地亚", "sk": "slovakia|slovak|斯洛伐克",
    "xk": "kosovo|科索沃", "ba": "bosnia|bosnian|波黑", "cy": "cyprus|cypriot|塞浦路斯", "mn": "mongolia|mongolian|蒙古国",
    "kh": "cambodia|cambodian|柬埔寨", "la": "laos|laotian|老挝", "uz": "uzbekistan|乌兹别克斯坦",
    "cm": "cameroon|cameroonian|喀麦隆", "ao": "angola|angolan|安哥拉", "td": "chadian|乍得", "bf": "burkina faso|布基纳法索",
    "mg": "madagascar|马达加斯加", "bw": "botswana|博茨瓦纳", "na": "namibia|纳米比亚", "mw": "malawi|马拉维", "gn": "guinean|几内亚",
    "is": "iceland|icelandic|冰岛", "al": "albania|albanian|阿尔巴尼亚", "mk": "north macedonia|北马其顿", "me": "montenegro|黑山",
    "si": "slovenia|slovenian|斯洛文尼亚", "lu": "luxembourg|卢森堡", "mt": "maltese|马耳他", "gl": "greenland|格陵兰",
    "tm": "turkmenistan|土库曼斯坦", "tj": "tajikistan|塔吉克斯坦", "kg": "kyrgyzstan|吉尔吉斯斯坦", "bt": "bhutan|不丹", "mv": "maldives|马尔代夫",
    "pg": "papua new guinea|巴布亚新几内亚", "fj": "fiji|斐济", "jm": "jamaica|jamaican|牙买加", "do": "dominican republic|多米尼加",
    "sv": "el salvador|萨尔瓦多", "ni": "nicaragua|尼加拉瓜", "cr": "costa rica|哥斯达黎加",
    "kz": "kazakhstan|kazakh|哈萨克斯坦", "ge": "georgian|格鲁吉亚", "am": "armenia|亚美尼亚", "az": "azerbaijan|阿塞拜疆",
}
_ORGANISATIONS: dict[str, str] = {
    "fed": "federal reserve|the fed|fed|fomc|federal open market committee|美联储|联储",
    "ecb": "european central bank|ecb|欧央行|欧洲央行|欧洲中央银行",
    "boj": "bank of japan|boj|日本央行|日本銀行|日本银行|日銀|日银",
    "boe": "bank of england|boe|英国央行|英格兰银行",
    "pboc": "people's bank of china|peoples bank of china|pboc|中国人民银行|人民银行",
    "bok": "bank of korea|bok|韩国央行", "rba": "reserve bank of australia|rba|澳洲联储",
    "rbi": "reserve bank of india|rbi", "snb": "swiss national bank|snb",
    "un": "united nations|u.n.|un|联合国|聯合國|国連",
    "unsc": "security council|安理会", "unga": "general assembly|联合国大会|联大",
    "who": "world health organization|who|世卫组织|世界卫生组织|世界保健機関",
    "imf": "international monetary fund|imf|国际货币基金组织", "worldbank": "world bank|世界银行",
    "wto": "world trade organization|wto|世贸组织", "iaea": "iaea|international atomic energy agency|国际原子能机构",
    "nato": "nato|北约", "opec": "opec|opec+|欧佩克", "asean": "asean|东盟", "icc": "icc|international criminal court|国际刑事法院",
    "scotus": "supreme court|最高法院|最高裁", "congress": "congress|国会", "senate": "senate|参议院",
    "house": "house of representatives|us house|众议院", "sec": "securities and exchange commission",
    "doj": "justice department|department of justice|doj|司法部", "pentagon": "pentagon|五角大楼",
    "hezbollah": "hezbollah|hizbollah|hizbullah|真主党", "hamas": "hamas|哈马斯", "houthi": "houthi|houthis|胡塞",
    "unifil": "unifil|联黎部队", "nbs": "国家统计局|national bureau of statistics",
}
_PEOPLE: dict[str, str] = {
    "trump": "trump|特朗普|トランプ", "putin": "putin|普京|プーチン",
    "zelensky": "zelensky|zelenskyy|zelenskiy|zelensky's|泽连斯基|ゼレンスキー",
    "xi": "xi jinping|xi|习近平", "netanyahu": "netanyahu|内塔尼亚胡", "vance": "vance|万斯",
    "guterres": "guterres|古特雷斯", "modi": "modi|莫迪", "takaichi": "takaichi|高市早苗|高市",
    "powell": "powell|鲍威尔", "lagarde": "lagarde|拉加德", "ueda": "ueda|植田和男|植田",
    "macron": "macron|马克龙", "merz": "merz|默茨", "starmer": "starmer|斯塔默", "musk": "musk|马斯克",
    "khamenei": "khamenei|哈梅内伊", "pollard": "pollard|波拉德", "erdogan": "erdogan|埃尔多安",
    "lula": "lula|卢拉", "leejaemyung": "lee jae myung|李在明", "huang": "jensen huang|黄仁勋",
}
_COMPANIES: dict[str, str] = {
    "nvidia": "nvidia|nvidia's|英伟达|エヌビディア", "openai": "openai", "anthropic": "anthropic", "tsmc": "tsmc|台积电",
    "samsung": "samsung|三星", "skhynix": "sk hynix|hynix|sk海力士|海力士", "apple": "apple|苹果公司", "google": "google|alphabet|谷歌",
    "microsoft": "microsoft|微软", "amazon": "amazon|亚马逊", "meta": "meta|facebook", "tesla": "tesla|特斯拉",
    "huawei": "huawei|华为", "byd": "byd|比亚迪", "alibaba": "alibaba|阿里巴巴", "tencent": "tencent|腾讯",
    "softbank": "softbank|软银|ソフトバンク", "toyota": "toyota|丰田|トヨタ", "boeing": "boeing|波音", "spacex": "spacex",
    "jpmorgan": "jpmorgan|jp morgan|摩根大通", "goldman": "goldman|goldman sachs|高盛", "asml": "asml|阿斯麦",
    "micron": "micron|美光", "intel": "intel|英特尔", "evergrande": "evergrande|恒大", "vanke": "vanke|万科",
}
# Shared concepts. Kept separate from names: they carry less identity.
_CONCEPTS: dict[str, str] = {
    "ratehike": "rate hike|rate hikes|rate increase|rate increases|rate rise|rate rises|raises rates|raise rates|raised rates|"
                "raising rates|hikes rates|hike rates|hiked rates|raises interest rates|raise interest rates|raises key rate|"
                "increases key interest rate|raises benchmark rate|hikes key rate|hikes rate|raises rate|hikes interest rates|"
                "raises its benchmark interest rate|加息|上调利率|利上げ|提高利率",
    "ratecut": "rate cut|rate cuts|cuts rates|cut rates|cutting rates|lowers rates|lower rates|cuts interest rates|cut interest rates|"
               "cuts key rate|cuts benchmark rate|降息|下调利率|利下げ",
    "ratehold": "holds rates|hold rates|keeps rates|keep rates|rates on hold|rate on hold|rate hold|holds key rate|holds key interest rate|"
                "rates unchanged|rate unchanged|leaves rates|holds interest rates|rate maintained|rates steady|维持利率|利率不变|据え置き",
    "ceasefire": "ceasefire|cease-fire|ceasefires|truce|truces|armistice|停火|休战|停戦",
    "tariff": "tariff|tariffs|关税|関税", "sanction": "sanction|sanctions|sanctioned|sanctioning|制裁",
    "exportcontrol": "export control|export controls|export curbs|export ban|export curb|chip curbs|chip controls|出口管制|出口限制",
    "earthquake": "earthquake|earthquakes|quake|地震", "tsunami": "tsunami|海啸|津波", "ebola": "ebola|埃博拉",
    "flood": "flood|floods|flooding|洪水|洪灾|洪涝", "typhoon": "typhoon|hurricane|cyclone|台风|飓风|台風",
    "strike": "strike|strikes|airstrike|airstrikes|air strike|air strikes|空袭|空爆",
    "missile": "missile|missiles|ballistic|导弹|ミサイル", "drone": "drone|drones|uav|无人机|ドローン",
    "election": "election|elections|vote|votes|voters|选举|大选|選挙", "budget": "budget|budgets|预算|予算",
    "inflation": "inflation|cpi|consumer prices|通胀|通货膨胀|居民消费价格|物価", "ppi": "ppi|producer prices|工业生产者出厂价格",
    "gdp": "gdp|gross domestic product|国内生产总值", "jobs": "payrolls|nonfarm|unemployment|jobless|失业率|就业",
    "industrialprofit": "industrial profits|industrial profit|工业企业利润", "exports": "exports|出口", "imports": "imports|进口",
    "trade": "trade|贸易|貿易", "nuclear": "nuclear|核武器|核电|核设施|核能|原子力", "cyberattack": "cyberattack|cyberattacks|cyber attack|hack|hackers|hacked|网络攻击",
    "refugee": "refugee|refugees|难民|難民", "peacekeeper": "peacekeeper|peacekeepers|peacekeeping|维和|维和人员",
}

_SYNONYM_GROUPS = (
    "kill kills killed killing dead deadly death deaths die dies died fatal toll",
    "attack attacks attacked attacking assault bomb bombs bombing bombed bombard strikes",
    "buy buys buying bought acquire acquires acquired acquisition takeover purchase purchases",
    "resign resigns resigned resignation quit quits quitting oust ousts ousted ouster remove removed removes removal impeach impeached impeachment",
    "sue sues sued suing lawsuit lawsuits",
    "probe probes investigate investigates investigation investigations investigating inquiry",
    "charge charges charged indict indicted indictment accuse accused accuses",
    "surge surges surged soar soars soared jump jumps jumped rally rallies rallied gain gains gained climb climbs climbed rise rises rising rose",
    "plunge plunges plunged fall falls fell falling slump slumps slumped drop drops dropped tumble tumbles tumbled slide slides slid decline declines declined sink sinks",
    "ban bans banned banning prohibit prohibits bar bars barred block blocks blocked",
    "extend extends extended extension prolong prolongs",
    "approve approves approved approval pass passes passed clear clears cleared",
    "invest invests investing investment investments",
    "win wins won victory", "halt halts halted suspend suspends suspended suspension stop stops stopped",
    "shoot shoots shot shooting gunman gunmen", "explosion explosions explode explodes blast blasts",
    "arrest arrests arrested detain detained detains", "merge merges merger mergers",
    "sentence sentenced sentences jail jailed prison",
    "launch launches launched launching", "protest protests protesters protester",
    "agree agrees agreed agreement deal deals pact accord",
    "force forces troop troops military army",
)
_SYNONYMS = {word: "~" + group.split()[0] for group in _SYNONYM_GROUPS for word in group.split()}


# Common characters of news headlines whose traditional and simplified forms
# differ. All Chinese patterns are written in simplified form.
_TRADITIONAL = str.maketrans(
    "亂亞佈佔併來個們倖倫傑債傷僅價億償優兒兩則剛創劇劉動務勞勢勵區協吳員問喪單國圍圖團執報場墜壓壘奧婦孫學實審將對導層屬島師幣張強彈後從復態慶應戰戶擊據擬擴敗敘數於時書會東條楊業構樂樑"
    "標橋機檢權歐殘殺毀氣決減測準滿漁漲澇濟灣災為烏無熱營爭爾獄獎獲環產當療發監確礦禮稅穩窮節範簽籲糧約紐級組結絡統綁經維網緊緬練縣縮總織繼續罰羅義習聞聯聲職臺與舉艦華萬葉蔣蕭藝藥蘇蘭處"
    "號術衛補襲規視訂計訊訟訪許訴診話調談請論謀謝證議譴護變財貧貨責買貸貼貿賀資賓賠賣賬賴購賽贏趙車軍載輛輸轟農這進遊運過適遷選還邊鄉鄧鄭醫釋針銀銅銷鋁鋰鋼錢鎮鐵長門開關陳陸隊際險雜離難"
    "雲電韓響項順頓領題額風颱飛養館馬馮騷驅驗體鳳麗黃黨齡龍龐",
    "乱亚布占并来个们幸伦杰债伤仅价亿偿优儿两则刚创剧刘动务劳势励区协吴员问丧单国围图团执报场坠压垒奥妇孙学实审将对导层属岛师币张强弹后从复态庆应战户击据拟扩败叙数于时书会东条杨业构乐梁"
    "标桥机检权欧残杀毁气决减测准满渔涨涝济湾灾为乌无热营争尔狱奖获环产当疗发监确矿礼税稳穷节范签吁粮约纽级组结络统绑经维网紧缅练县缩总织继续罚罗义习闻联声职台与举舰华万叶蒋萧艺药苏兰处"
    "号术卫补袭规视订计讯讼访许诉诊话调谈请论谋谢证议谴护变财贫货责买贷贴贸贺资宾赔卖账赖购赛赢赵车军载辆输轰农这进游运过适迁选还边乡邓郑医释针银铜销铝锂钢钱镇铁长门开关陈陆队际险杂离难"
    "云电韩响项顺顿领题额风台飞养馆马冯骚驱验体凤丽黄党龄龙庞")
_KANA_RE = re.compile(r"[\u3040-\u30ff]")

# "Strike" is a weapon in some headlines and a walkout, a lightning bolt or a
# turn of phrase in others. A title with victims or weapons is never rewritten:
# a missed walkout costs little, a missed attack a lot.
_VIOLENCE_RE = re.compile(
    r"\b(?:kill\w*|dead|die[sd]?|deaths?|wound\w*|injur\w*|casualt\w*|missiles?|drones?|air ?strikes?|bomb\w*|rockets?|military|troops|army|gaza|hezbollah|houthis?|hamas)\b",
    re.IGNORECASE)
_WALKOUT_RE = re.compile(
    r"\b((?:general|rail(?:way)?|teachers?'?|doctors?'?|nurses?'?|pilots?'?|dock ?workers?'?|workers?'?|labou?r|transport|airline|"
    r"tube|metro|hunger|public[- ]sector|unions?'?|writers?'?|actors?'?|auto ?workers?'?|postal|truckers?'?|drivers?'?|farmers?'?|employees?'?)) (?:strikes?|striking)\b|"
    r"\bstrike (?=action|ballot|vote|mandate|over pay|for (?:better|higher) )|\b(?:on|call(?:s|ed|ing)? (?:off )?(?:a |for (?:a )?)?|avert(?:s|ed)?(?: a)?) strike\b",
    re.IGNORECASE)
_IDIOM_STRIKE_RE = re.compile(
    r"\blightning strikes?\b|\bstrikes? (?=gold\b|(?:a |an |new |pay |trade |peace |landmark |historic |first |rare |tentative |preliminary )*"
    r"(?:deals?|agreement|partnership|pact|accord|balance|chord|tone)\b)", re.IGNORECASE)


def _plain_strikes(text: str) -> str:
    text = re.sub(r"\blightning strikes?\b", "lightning", text, flags=re.IGNORECASE)
    if _VIOLENCE_RE.search(text):
        return text
    return _IDIOM_STRIKE_RE.sub("reach ", _WALKOUT_RE.sub(lambda match: f"{match.group(1) or ''} walkout ", text))


# Two-character names of a side in a conflict also occur inside other words.
_SIDES = (
    (re.compile(r"以军(?![事功人队用])|以方(?![便式案法向位面形针])"), "以色列"), (re.compile(r"(?<![完健优精])美方(?![案式法面])|美军"), "美国"),
)
# Characters that Japan and the mainland share against the traditional form. A
# headline that mixes them with traditional characters is Japanese.
_SHARED_NEW_FORMS = frozenset("国会学体声当点来属区医参写宝寿将屡岛带惨担择拥摄据断旧昼晓条枢栄楼欧毒決沢浅湿済焼犠独献画発県県礼祢称穏窃粛経絵総縦聴脳蔵虫蚕蛍覚誉触訳読豊軽辞辺逓遅酔釈鉄鋳録関険隠雑霊頼顕駅験塩麦黄斉働気実効図囲圏塁壌売変奨姫嬢寛専対尽労毎発営従歩")


def _is_japanese(text: str) -> bool:
    return _KANA_RE.search(text) is not None or any(char in _SHARED_NEW_FORMS for char in text)


def normalize_text(value: object) -> str:
    text = unicodedata.normalize("NFKC", str(value or "")).replace("\u2019", "'").replace("\u2018", "'")
    text = text.replace("\u201c", '"').replace("\u201d", '"').replace("\u2013", "-").replace("\u2014", " - ")
    text = _HTML_RE.sub(" ", text)
    if _CJK_RE.search(text):
        simplified = text.translate(_TRADITIONAL)
        # Japanese keeps its own forms, which the patterns spell out.
        if simplified != text and not _is_japanese(text):
            text = simplified
    return _SPACE_RE.sub(" ", text).strip()


def _alias_table() -> tuple[re.Pattern[str], dict[str, str], re.Pattern[str], dict[str, str]]:
    latin: dict[str, str] = {}
    cjk: dict[str, str] = {}
    for prefix, table in (("c", _COUNTRIES), ("o", _ORGANISATIONS), ("p", _PEOPLE), ("b", _COMPANIES), ("k", _CONCEPTS)):
        for identifier, spellings in table.items():
            for spelling in spellings.split("|"):
                (cjk if _CJK_RE.search(spelling) else latin)[spelling.casefold()] = f"{prefix}:{identifier}"

    def pattern(words: dict[str, str]) -> str:
        return "|".join(re.escape(word) for word in sorted(words, key=lambda word: (-len(word), word)))

    return (
        re.compile(rf"(?<![a-z0-9])(?:{pattern(latin)})(?:'s)?(?![a-z0-9])"), latin,
        re.compile(pattern(cjk)), cjk,
    )


_LATIN_RE, _LATIN, _CJK_ALIAS_RE, _CJK_ALIAS = _alias_table()
# These words are ordinary English in lower case; only the original
# capitalisation shows that a name is meant.
_CASE_SENSITIVE = {"us": "US", "who": "WHO", "un": "UN", "eu": "EU", "sec": "SEC", "meta": "Meta", "apple": "Apple",
                   "xi": "Xi", "icc": "ICC", "house": "House", "congress": "Congress", "senate": "Senate", "intel": "Intel",
                   "hack": "hack", "turkey": "Turkey", "bok": "BOK", "fed": "Fed"}


_RATE_WORDS = (r"(?:(?:its|the|a|benchmark|key|policy|interest|official|main|bank|lending|borrowing|deposit|cash|repo|"
               r"base|quarter|point|federal|fed|funds|up|down|on|at)[ -]+){0,5}")
_RATE_PHRASES = (
    (re.compile(rf"\b(?:rais(?:es?|ed|ing)|hik(?:es?|ed|ing)|lift(?:s|ed|ing)?|increas(?:es?|ed|ing))[ -]+{_RATE_WORDS}rates?\b", re.I), "rate hike"),
    (re.compile(rf"\b(?:cut(?:s|ting)?|lower(?:s|ed|ing)?|slash(?:es|ed)?|reduc(?:es?|ed|ing))[ -]+{_RATE_WORDS}rates?\b", re.I), "rate cut"),
    (re.compile(rf"\b(?:h(?:olds?|eld)|keeps?|kept|maintain(?:s|ed)?|leaves?|left)[ -]+{_RATE_WORDS}rates?\b"
                r"|\brates?\s+(?:were |was |is |are )?(?:on hold|maintained|unchanged|steady|held)\b", re.I), "rate hold"),
)


def _canonicalize(text: str) -> str:
    """Replace reviewed names by ``\x01kind:id\x02`` markers."""
    text = _plain_strikes(text)
    for side, name in _SIDES:
        text = side.sub(name, text)
    for expression, phrase in _RATE_PHRASES:
        text = expression.sub(lambda match, phrase=phrase: f" {phrase} ", text)  # type: ignore[misc]
    folded = text.casefold()
    aligned = len(folded) == len(text)

    def latin(match: re.Match[str]) -> str:
        word = match.group(0)
        base = word[:-2] if word.endswith("'s") and word not in _LATIN else word
        original = text[match.start():match.start() + len(base)] if aligned else base
        required = _CASE_SENSITIVE.get(base)
        if required is not None and aligned and original != required and original != required.upper():
            return word
        return f" \x01{_LATIN.get(base) or _LATIN[word]}\x02 "

    if aligned:
        # "US" and "Us" differ; the lower-case pronoun is not in the table.
        folded = re.sub(r"(?<![A-Za-z0-9.])US(?![A-Za-z0-9])", "\x03\x03", text).casefold().replace("\x03\x03", "\x03\x03")
        result: list[str] = []
        cursor = 0
        for match in re.finditer(r"\x03\x03|" + _LATIN_RE.pattern, folded):
            result.append(folded[cursor:match.start()])
            result.append(" \x01c:us\x02 " if match.group(0) == "\x03\x03" else latin(match))
            cursor = match.end()
        result.append(folded[cursor:])
        replaced = "".join(result)
    else:
        replaced = _LATIN_RE.sub(latin, folded)
    return _CJK_ALIAS_RE.sub(lambda match: f" \x01{_CJK_ALIAS[match.group(0)]}\x02 ", replaced)


def stem(word: str) -> str:
    if word in _SYNONYMS:
        return _SYNONYMS[word]
    if len(word) > 5 and word.endswith("ies"):
        return word[:-3] + "y"
    for suffix in ("ings", "ing", "ers", "ed", "es", "s"):
        if word.endswith(suffix) and len(word) - len(suffix) >= (3 if suffix == "s" else 4) and not word.endswith("ss"):
            return word[: -len(suffix)]
    return word[:-1] if len(word) > 4 and word.endswith("e") else word


@dataclass(frozen=True, slots=True)
class TextFeatures:
    """Tokens in reading order, with names, concepts and figures marked."""

    tokens: tuple[str, ...]

    @property
    def names(self) -> frozenset[str]:
        return frozenset(token for token in self.tokens if token[:2] in {"c:", "o:", "p:", "b:"})

    @property
    def concepts(self) -> frozenset[str]:
        return frozenset(token[2:] for token in self.tokens if token.startswith("k:"))


# "South Korea's central bank" and "BOK" are the same actor.
_CENTRAL_BANKS = {"c:us": "o:fed", "c:eu": "o:ecb", "c:jp": "o:boj", "c:gb": "o:boe", "c:cn": "o:pboc", "c:kr": "o:bok",
                  "c:au": "o:rba", "c:in": "o:rbi", "c:ch": "o:snb"}


def _name_central_banks(tokens: list[str]) -> list[str]:
    result: list[str] = []
    index = 0
    while index < len(tokens):
        if tokens[index] in _CENTRAL_BANKS and tokens[index + 1:index + 3] == ["central", "bank"]:
            result.append(_CENTRAL_BANKS[tokens[index]])
            index += 3
        else:
            result.append(tokens[index])
            index += 1
    return result


def _number(token: str) -> str | None:
    percent = token.endswith("%")
    digits = token.rstrip("%").replace(",", "")
    if digits.count(".") > 1:
        return None
    try:
        value = float(digits)
    except ValueError:
        return None
    if not math.isfinite(value):
        return None
    if not percent and value == int(value) and (value < 13 or 1900 <= value <= 2035):
        return None  # small counts and years are not distinguishing figures
    return f"n:{value:g}{'%' if percent else ''}"


@lru_cache(maxsize=12000)
def extract_features(text: str) -> TextFeatures:
    tokens: list[str] = []
    for raw in _TOKEN_RE.findall(_canonicalize(normalize_text(text)).replace("'s ", " ")):
        if raw[0] == "\x01":
            tokens.append(raw[1:-1])
        elif raw[0].isdigit():
            number = _number(raw)
            if number is not None:
                tokens.append(number)
        elif _CJK_RE.match(raw):
            for index in range(len(raw) - 1):
                pair = raw[index:index + 2]
                if pair not in _CJK_STOP:
                    tokens.append(pair)
        elif len(raw) > 1 and raw not in STOPWORDS:
            tokens.append(stem(raw))
    return TextFeatures(tuple(_name_central_banks(tokens)))
