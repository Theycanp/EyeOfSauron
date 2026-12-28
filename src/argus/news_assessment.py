"""Explainable per-report news assessment.

The previous policy copied a fixed importance from the source, so a river-level
page from a government feed outranked a central-bank decision reported by a
newspaper. This module reads the report itself: what happened, to whom, how
big it is, and whether it happened or is merely expected or discussed. A
source only contributes a small prior.

No model and no network call is involved. Every contribution is returned as a
reason so an operator can see why something was ranked or kept silent.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from typing import Sequence

from .coverage_model import CoverageModel
from .news_text import extract_features, normalize_text


KIND_EVENT = "event"
KIND_DATA = "data_release"
KIND_STATEMENT = "statement"
KIND_PREVIEW = "preview"
KIND_ANALYSIS = "analysis"
KIND_OPINION = "opinion"
KIND_ROUNDUP = "roundup"
KIND_MEDIA = "media"
KIND_LIFESTYLE = "lifestyle"
KIND_ROUTINE = "routine"

COVERAGE_WEIGHT = 6.0
FACT_CASUALTIES = 5
SALIENCE_LEVELS = ((74.0, 5), (54.0, 4), (36.0, 3), (18.0, 2))


def importance_from_salience(salience: float) -> int:
    for threshold, level in SALIENCE_LEVELS:
        if salience >= threshold:
            return level
    return 1


@dataclass(frozen=True, slots=True)
class NewsAssessment:
    salience: float
    urgency: int
    kind: str
    realized: bool
    topic: str | None
    reasons: tuple[str, ...]
    casualties: int = 0

    @property
    def importance(self) -> int:
        return importance_from_salience(self.salience)

    @property
    def interruptible(self) -> bool:
        """Whether this report, by its form, may interrupt the reader."""
        return self.realized and self.kind in {KIND_EVENT, KIND_DATA}


@dataclass(frozen=True, slots=True)
class _Impact:
    label: str
    points: float
    urgency: int
    topic: str
    text: re.Pattern[str] | None = None
    tokens: re.Pattern[str] | None = None


def _rx(pattern: str) -> re.Pattern[str]:
    return re.compile(pattern, re.IGNORECASE)


_TOP_BANKS = r"o:(?:fed|ecb|boj|pboc)"
_RATE = r"k:rate(?:hike|cut|hold)"
_LEADER = (r"(?:president|prime minister|\bpm\b|premier|chancellor|king|queen|pope|supreme leader|secretary[- ]general|"
           r"head of state|vice[- ]president|\bvp\b|foreign minister|defen[cs]e minister|finance minister|"
           r"central bank (?:governor|chief)|(?:bank of \w+|reserve bank|\bfed\b|\becb\b|\bboj\b|\bboe\b) (?:governor|chair\w*|president|chief)|(?:央行|人民银行)行长|总统|总理|首相|主席|国王|最高领袖|秘书长|大統領|総理)")

# Each entry is one auditable reason. ``tokens`` runs over canonical tokens, so
# it covers English, Chinese and Japanese spellings at once.
_IMPACTS: tuple[_Impact, ...] = (
    # Only the bank itself acting counts as a decision. Commentary that merely
    # mentions a bank and rates is policy talk.
    _Impact("主要央行利率决定", 40, 5, "economy", text=_rx(
        r"\b(?:fed|federal reserve|fomc|ecb|european central bank|boj|bank of japan|pboc|people's bank of china)\b(?: \w+){0,2} "
        r"(?:raises|hikes|cuts|lowers|slashes|holds|keeps|leaves|maintains|increases|lifts|unanimously \w+)\b.{0,40}\brates?\b|"
        r"\b(?:fed|ecb|boj)(?: (?!rate)\w+)? (?:hikes|raises|cuts|holds)\b(?! \w+ (?:forecast|estimate|view|outlook|stake))|"
        r"(?:美联储|欧洲央行|日本央行|日本银行|日銀|日本銀行|人民银行|央行)(?:宣布|决定|将)?.{0,8}(?:加息|降息|降准|利上げ|利下げ|维持.{0,6}利率|据え置)")),
    _Impact("央行利率决定", 28, 4, "economy", text=_rx(
        r"\b(?:boe|bank of england|bok|bank of korea|rba|rbi|snb|swiss national bank|bank of canada|riksbank|norges bank|banxico|brazil's central bank)\b(?: \w+){0,2} "
        r"(?:raises|hikes|cuts|lowers|holds|keeps|leaves|maintains|increases|lifts)\b.{0,40}\brates?\b|\bbank rate (?:maintained|increased|reduced|raised|cut)")),
    _Impact("央行政策动向", 17, 3, "economy", tokens=_rx(rf"(?:{_TOP_BANKS}|o:boe).*{_RATE}|{_RATE}.*(?:{_TOP_BANKS}|o:boe)")),
    _Impact("主要央行利率决定", 38, 5, "economy", text=_rx(
        r"fomc statement|monetary policy decisions?$|guideline for money market operations|降准|存款准备金率.{0,8}下调|下调.{0,12}存款准备金率|"
        r"(?:贷款市场报价利率|lpr).{0,12}(?:下调|下降)")),
    _Impact("利率变动", 10, 2, "economy", tokens=_rx(_RATE)),
    _Impact("战争或政变", 52, 5, "security", text=_rx(
        r"\bdeclares? war\b|\binvades\b|\bseizes? power in\b|\bmilitary coup\b|\b(?:stages?|staged|launch\w*|attempts?) (?:a |an )?(?:\w+ )?coup\b|\bcoup (?:topples|ousts)|\bnuclear (?:strike|attack) on\b|"
        r"\b(?:declares?|imposes?) martial law\b|宣战|发动政变|宣布戒严|全面入侵|宣戦")),
    _Impact("战争或停火", 30, 4, "security", text=_rx(
        r"\binvasion (?:begins|of)\b|\bcoup\b(?! de grace)|martial law|政变|戒严|入侵")),
    _Impact("停火进展", 30, 5, "security", tokens=_rx(r"k:ceasefire")),
    _Impact("军事打击", 26, 4, "security", tokens=_rx(
        r"(?:k:(?:missile|drone|strike)).*(?:~kill|~attack|k:missile|k:drone|k:strike|c:[a-z]+)|~attack.*(?:k:missile|k:drone)|"
        r"~kill.*(?:k:strike|k:missile|k:drone)")),
    # One state striking another is the plainest form of escalation there is.
    _Impact("国家间攻击", 34, 5, "security", tokens=_rx(
        r"c:[a-z]+ (?:\S+ ){0,2}(?:~attack|k:strike|k:missile|k:drone|invad|bombard|pound|retaliat) (?:\S+ ){0,3}c:[a-z]+")),
    _Impact("军事行动或对峙", 22, 4, "security", text=_rx(
        r"shoots? down|shot down|scrambles? (?:jets|fighters)|airspace (?:violation|breach|closed)|military drills?|"
        r"maritime drills?|naval blockade|blockade|troops (?:enter|cross|deploy|mass)|deploys? .{0,20}(?:troops|carrier|warships?)|"
        r"mobili[sz]ation|ballistic missile|\b(?:test\w*|test-fir\w+|fir(?:es|ed|ing)|launch\w*)\b.{0,40}\bmissiles?\b|\bmissiles?\b.{0,20}\b(?:tests?|launch\w*)\b|死于.{0,8}空袭|空袭.{0,12}(?:打死|丧生)|"
        r"军演|演训|击落|封锁|发射.{0,8}导弹|弾道ミサイル|highest alert")),
    _Impact("恐怖袭击或枪击", 26, 5, "security", text=_rx(
        r"terror(?:ist)? attack|mass shooting|suicide bomb|car bomb|assassinat|hostages?|gunm[ae]n .{0,30}kill|恐怖袭击|枪击|遇刺|人质")),
    _Impact("领导层突变", 32, 5, "politics", text=_rx(
        rf"{_LEADER}.{{0,60}}(?:resign|steps? down|stepping down|oust|removed|impeach|convict|arrest|dies\b|dead\b|killed|assassinat|"
        rf"no[- ]confidence|辞职|下台|弹劾|去世|逝世|被罢免|辞任)|"
        # "Ousted PM returns" describes a person; "ousts PM" reports an act.
        rf"(?:\bousts?\b|\bousting\b|impeach|topple|resignation of|death of)\w*.{{0,40}}{_LEADER}|罢免")),
    _Impact("领导层突变", 26, 4, "politics", tokens=_rx(r"p:xi.*(?:~resign|~probe|purge)|(?:~resign|~probe|purge).*p:xi")),
    _Impact("反对派或参选资格", 20, 3, "politics", text=_rx(
        r"barred from (?:running|office|politics)|(?:voids?|disqualif\w+|bans?|jails?) .{0,40}(?:candidate|presidential bid|opposition leader)|opposition leader .{0,30}(?:arrest|jail|detain|kill)")),
    _Impact("领导层更替", 24, 4, "politics", text=_rx(
        rf"(?:sworn in|inaugurat|elected|appoints?|names?|任命|就任|当选|选举产生).{{0,50}}{_LEADER}|"
        rf"{_LEADER}.{{0,40}}(?:sworn in|elected|re-?elected|当选|就职)|new prime minister|new president|new government")),
    _Impact("选举结果", 24, 4, "politics", text=_rx(
        r"wins? .{0,30}(?:election|vote|majority|presidency|referendum)|(?:election|referendum) (?:results?|win|victory|defeat|landslide)|"
        r"(?:loses?|concedes?|flips?) .{0,30}(?:election|majority|control|house|senate)|exit polls?|take(?:s)? control of (?:the )?(?:house|senate|congress)|"
        r"(?:democrats?|republicans?|gop|labour|conservatives?|opposition|coalition|party)\b.{0,30}\b(?:wins?|sweeps?|clinch(?:es)?|flips?|retains?|loses?|secures?)\b.{0,40}"
        r"(?:landslide|control|majority|midterms?|house|senate|congress|parliament|election)|(?:midterms?|election) (?:sweep|rout|upset)|"
        r"(?:calls?|brings forward|advances?) .{0,30}(?:snap )?(?:presidential )?elections?")),
    _Impact("立法或最高司法决定", 22, 4, "politics", text=_rx(
        r"(?:passes|passed|approves?|votes? (?:overwhelmingly )?to|overrid|signs?|signed|vetoe?s?|enacts?|adopts?).{0,60}"
        r"(?:\bbill\b|\blaw\b|legislation|\bact\b|\bveto\b|\bban\b|budget|treaty|resolution)|supreme court (?:rules?|lets?|strikes?|blocks?|upholds?|allows?|throws?|overturns?)|"
        r"declares? .{0,20}(?:unconstitutional|illegal)|通过.{0,20}(?:法案|决议)|最高法院")),
    _Impact("预算或政府停摆", 20, 3, "politics", text=_rx(r"government shutdown|shutdown (?:begins|ends|looms|stopgap)|stopgap|funding (?:deal|bill)|coalition (?:deal|collapse|breakthrough)")),
    _Impact("制裁、关税或出口管制", 26, 4, "politics", tokens=_rx(r"k:(?:sanction|exportcontrol|tariff)")),
    _Impact("限制或反制措施", 20, 4, "politics", text=_rx(
        r"\bretaliat|countermeasures?|\b(?:curbs?|restricts?|tightens?|blocks?|bars?|limits?)\b.{0,30}\b(?:china|chinese|russia\w*|us|exports?|imports?|access|chips?|investment)|blacklist|entity list|export ban|bans? (?:chinese|russian|us|american|imports?|exports?)|"
        r"(?:chinese|russian) \w+ ban|反制|实体清单|不可靠实体|反倾销|绝交|断交|expels? .{0,20}diplomats?")),
    _Impact("大国协议或外交进展", 26, 4, "diplomacy", text=_rx(
        r"(?:trade|peace|nuclear|security|defen[cs]e|arms|climate|free[- ]trade|minerals?) (?:deal|agreement|treaty|pact|accord)\b.{0,40}"
        r"(?:signed|reached|agreed|struck|sealed|signature|extend|collaps)?|(?:sign|reach|strike|seal|clinch|extend)\w*.{0,50}(?:trade|peace|nuclear|security|defen[cs]e|free[- ]trade) "
        r"(?:deal|agreement|treaty|pact|accord|truce)|normali[sz]e (?:ties|relations)|restores? (?:diplomatic )?(?:ties|relations)|"
        r"贸易协定|自由贸易协定|签署.{0,16}(?:协定|协议)|达成.{0,12}(?:协议|共识)|建交|复交")),
    _Impact("首脑会晤", 18, 3, "diplomacy", text=_rx(
        r"\bsummit\b|(?:trump|xi|putin|zelensk\w*|modi|takaichi|macron|merz)\b.{0,30}\b(?:meets?|met|holds? talks|talks with|call(?:s|ed)?)\b.{0,30}"
        r"(?:trump|xi\b|putin|zelensk|modi|takaichi|macron|merz)|首脑会|元首|会谈|峰会|習近平|习近平")),
    _Impact("主要经济体关键数据", 24, 3, "economy", tokens=_rx(
        r"c:(?:us|cn|eu|jp).*k:(?:gdp|inflation|industrialprofit|ppi)|k:(?:gdp|inflation|industrialprofit|ppi).*c:(?:us|cn|eu|jp)|c:(?:us|cn|eu|jp).*(?:k:exports.*(?:~surge|~plunge|n:)|k:jobs.*(?:~surge|~plunge|n:|rate|claim))")),
    _Impact("主要经济体关键数据", 24, 3, "economy", text=_rx(
        r"nonfarm payrolls?|(?:core )?pce\b.{0,40}|(?:us|u\.s\.|china|chinese|euro[- ]?zone|japan)(?:'s|n)? .{0,30}(?:retail sales|consumer spending|factory output|industrial output|"
        r"manufacturing pmi|economy (?:grew|shrank|contract|expand|grows|shrinks)|exports|home sales)|国内生产总值|居民消费价格|社会消费品零售|规模以上工业|固定资产投资|制造业采购经理")),
    _Impact("经济数据", 12, 2, "economy", tokens=_rx(r"k:(?:gdp|inflation|jobs|ppi|industrialprofit)|k:exports.*(?:~surge|~plunge|n:)")),
    _Impact("企业业绩", 14, 3, "business", text=_rx(
        r"(?:revenue|profits?|forecasts?|earnings|outlook|sales|guidance|bookings)\b.{0,50}(?:beat|top(?:s|ped)?\b|miss|above|below|estimate|expectation|underwhelm|disappoint|record|surg|jump|plung|slump)|"
        r"(?:beats?|tops?|misses|cuts?|raises?) .{0,30}(?:estimates|expectations|forecast|outlook|guidance)|profit warning")),
    _Impact("船只或客机遇袭", 30, 4, "security", text=_rx(
        r"\b(?:tanker|vessel|(?:cargo |container |merchant )?ship|bulk carrier|freighter|warship|frigate|ferry)s?\b(?!.{0,60}\b(?:cocaine|drugs?|narcotics|cannabis|smuggl\w+)\b).{0,30}"
        r"\b(?:(?:hit|struck|damaged|targeted|ablaze|on fire|sunk|sinks?)\b.{0,20}\b(?:projectiles?|missiles?|drones?|rockets?|mines?|gunfire|explosions?|torpedo\w*)|attacked|hijacked|seized|torpedoed|hitting .{0,12}\bmines?)\b|"
        r"\b(?:passenger (?:jet|plane)|airliner|jetliner|civilian (?:plane|aircraft))s?\b.{0,30}\b(?:(?:hit|struck|downed) by|shot down)\b(?! (?:lightning|bird|hail))|"
        r"(?:油轮|货轮|商船|货船|渡轮|船只|军舰|客机|民航机).{0,14}(?:遇袭|遭.{0,10}(?:击中|袭击|攻击|劫持|扣押)|触雷|被.{0,10}(?:击中|击落|扣押|劫持))|タンカー.{0,10}(?:攻撃|被弾|拿捕)")),
    _Impact("冲突升级", 17, 4, "security", text=_rx(
        r"\b(?:war|conflict|fighting|offensive|clashes|hostilities)\b.{0,40}\b(?:widen|escalat|intensif|spread|erupt|resum|deepen)|(?:widen|escalat|intensif|resum)\w*.{0,40}\b(?:war|conflict|fighting|offensive|strikes|attacks|hostilities|tensions)|"
        r"civilian (?:casualties|deaths)|nuclear (?:warheads?|test|weapons?|arsenal)|test.{0,40}\bweapons?\b|weapons? test|核武|核试验|冲突.{0,8}(?:升级|加剧)|平民伤亡|"
        r"(?:tanker|vessel|cargo ship|ship)s?\b.{0,30}(?:hit|attack|damaged|seized|struck|sunk|on fire|ablaze|mines?)|(?:attack|strike|mine)s?\b.{0,30}\b(?:tankers?|vessels?|ships?)")),
    _Impact("市场剧烈波动", 22, 4, "markets", text=_rx(
        r"(?:nasdaq|s&p|dow|nikkei|topix|hang seng|csi 300|kospi|ftse|stoxx|stocks|treasur(?:y|ies)|bonds?|gilts?|jgbs?|yen|yuan|dollar|euro|credit|oil|brent|gold|bitcoin|crypto|chip stocks|tech stocks).{0,40}"
        r"(?:plung|crash|collaps|soar|rout|sell-?off|circuit breaker|meltdown|worst (?:day|week|month|year)|biggest (?:drop|fall|gain|jump|rally|one-day)|record (?:low|drop)|halted)|"
        r"(?:rout|sell-?off|crash|meltdown)\b.{0,30}(?:stocks|shares|bonds|market)|trading (?:halted|suspended)|熔断|暴跌|暴涨")),
    _Impact("金融机构或主权危机", 32, 5, "finance", text=_rx(
        r"sovereign default|defaults? on .{0,20}(?:debt|bonds?)|bank run|bank (?:failure|collapse)|(?:government|emergency) (?:bailout|rescue)|"
        r"emergency (?:meeting|liquidity|loan)|债务违约|挤兑")),
    _Impact("破产重组", 18, 3, "business", text=_rx(r"\bbankruptc|files? for (?:bankruptcy|chapter 11|insolvency)|insolvenc|破产")),
    _Impact("大型企业重大事件", 20, 3, "business", tokens=_rx(
        r"b:[a-z]+.*(?:~buy|~merge|~investigate|~charge|~sue|~ban|~resign|~probe|~plunge|k:cyberattack|earning|revenue|profit|outlook|forecast|antitrust|layoff|recall|fine|settl)|"
        r"(?:~investigate|~charge|~sue|~ban|~probe|antitrust|fine|recall|k:cyberattack).*b:[a-z]+")),
    _Impact("并购", 16, 3, "business", text=_rx(
        r"(?:takeover|acqui(?:re|res|red|sition)|merger?|to buy|buyout|bid for|take ?over).{0,80}(?:billion|bn\b|亿)|(?:billion|bn\b).{0,60}(?:takeover|acquisition|merger|bid|buyout|\bdeal\b)|收购|并购")),
    _Impact("监管或刑事处罚", 14, 3, "business", text=_rx(
        r"antitrust|(?:fined?|penalty|settle(?:s|ment)?).{0,40}(?:billion|bn\b|million)|criminal charges|indict|prosecut|处罚|罚款|立案")),
    _Impact("重大灾害", 24, 4, "disaster", text=_rx(
        r"\bm(?:agnitude)? ?[7-9]\.\d|tsunami (?:warning|alert)|state of emergency|national emergency|大津波警報|特别重大|一级应急响应|海啸预警|volcan\w+ erupt|dam (?:burst|collapse)|"
        r"category [45]|super typhoon")),
    _Impact("灾害事故", 13, 3, "disaster", text=_rx(
        r"earthquake|tsunami|hurricane|typhoon|cyclone|wildfires?|floods?|landslide|explosion|blast\b|plane crash|(?:jet|helicopter|train|ferry|bus) (?:crash|collision|derail|capsiz)|derail|collapse[sd]?\b.{0,20}(?:building|bridge|mine)|"
        r"blackout|power outage|oil spill|地震|洪水|爆炸|火灾|坠毁|山体滑坡|事故|噴火|火山")),
    _Impact("公共卫生", 20, 4, "health", text=_rx(
        r"public health emergency|pandemic|outbreak(?! of (?:the )?(?:\w+ )?(?:war|fighting|hostilities|violence|conflict|clashes))|\bebola\b|cholera|bird flu|h5n1|mpox|疫情|暴发|霍乱|アウトブレイク")),
    _Impact("网络攻击或数据泄露", 18, 3, "technology", tokens=_rx(r"k:cyberattack")),
    _Impact("网络攻击或数据泄露", 13, 3, "technology", text=_rx(r"data breach|ransomware|cyber (?:incident|security incident)|\bexploit\b.{0,60}(?:crypto|million|withdraw)|(?:crypto|bitcoin|stablecoin|exchange|bridge)\b.{0,40}\b(?:hack|exploit|drain|stolen)|不正アクセス|数据泄露")),
    _Impact("技术或监管里程碑", 14, 3, "technology", text=_rx(
        r"(?:ai|artificial intelligence|chips?|semiconductors?|hbm\w*|quantum|reactor|rocket|spacecraft|moon|mars)\b.{0,50}(?:launch|unveil|first|breakthrough|record|ban|rule|regulat|mass (?:output|production)|invest|billion)|"
        r"(?:launch|unveil|first|breakthrough|mass (?:output|production)).{0,50}\b(?:ai|chips?|semiconductors?|quantum|reactor|rocket|spacecraft)\b|人工智能|半导体|芯片")),
    _Impact("高层人事或反腐", 24, 3, "politics", text=_rx(
        r"开除党籍|双开|严重违纪|接受审查调查|expel\w* .{0,40}(?:party|mayor|general|minister|official)|(?:general|minister|mayor|official).{0,40}(?:corruption|graft|purge)|purge")),
    _Impact("中国重大政策", 24, 3, "policy", text=_rx(
        r"中央经济工作会议|政治局会议|五年规划|全国人大|两会|国务院关于|中共中央.{0,12}国务院|全国财政工作会议|politburo|"
        r"china(?:'s)? .{0,30}(?:stimulus|deficit|special bonds?|fiscal (?:spending|policy|support)|growth target|monetary easing)")),
    _Impact("欧盟立法", 20, 3, "policy", text=_rx(
        r"\b(?:eu|european (?:union|parliament|commission))\b.{0,40}(?:agree|adopt|reach|approv|unveil|clear)\w*.{0,50}(?:framework|rules?\b|law\b|regulation|agreement|tools?|powers)")),
    _Impact("拘押或外交纠纷", 14, 3, "diplomacy", text=_rx(r"\b(?:detention|detained|detains|hostage|spying|espionage)\b.{0,60}\b(?:in|national|citizen|journalist|diplomat)|拘押|扣押|间谍")),
    _Impact("抗议或社会动荡", 16, 3, "politics", text=_rx(r"\briots?\b|mass protests?|protests? (?:erupt|turn|spread|shut|besieg)|general strike|nationwide strike|crackdown|骚乱|抗议|镇压")),
    _Impact("人道危机", 16, 3, "world", text=_rx(r"famine|humanitarian (?:crisis|catastrophe)|displaced|refugees|饥荒|流离失所|人道(?:主义)?(?:危机|灾难)")),
    _Impact("国际司法行动", 18, 3, "politics", text=_rx(r"arrest warrants?|war crimes|genocide|international court|逮捕令|战争罪")),
    _Impact("重大财政举措", 16, 3, "economy", text=_rx(
        r"(?:record|adopts?|approves?|unveils?|passes) .{0,20}budget|spending (?:review|plan)|tax (?:cut|hike|rise|reform)s?|debt ceiling|downgrades?|cuts? .{0,20}(?:rating|outlook)|"
        r"defen[cs]e (?:overhaul|spending|budget)|military spending")),
    _Impact("移民或边境政策", 12, 2, "politics", text=_rx(r"\bdeport|immigration (?:ban|curbs|crackdown)|net migration|border (?:closed|closure)|visa ban")),
    _Impact("能源供应", 16, 3, "markets", text=_rx(r"\bopec\+?\b|oil (?:output|supply|exports?|embargo)|\blng\b|strait of hormuz|tanker(?:s)? (?:attack|seiz)|gas (?:supply|supplies|pipeline)|pipeline (?:blast|attack)|成品油价格")),
)

_ACTOR_POINTS = {
    "c:us": 9, "c:cn": 10, "c:jp": 8, "c:ru": 8, "c:eu": 7, "c:gb": 6, "c:de": 6, "c:fr": 6, "c:in": 5, "c:il": 6, "c:ir": 7,
    "c:ua": 7, "c:tw": 8, "c:kr": 6, "c:kp": 7, "c:sa": 5, "c:tr": 4, "c:ca": 4, "c:au": 4, "c:br": 4, "c:it": 4, "c:es": 3,
    "o:fed": 9, "o:ecb": 8, "o:boj": 8, "o:pboc": 9, "o:boe": 6, "o:un": 4, "o:unsc": 6, "o:nato": 7, "o:opec": 6, "o:who": 4,
    "o:imf": 5, "o:scotus": 6, "o:congress": 5, "o:senate": 4, "o:house": 3, "o:pentagon": 6, "o:wto": 4, "o:icc": 4,
    "o:hezbollah": 4, "o:hamas": 4, "o:houthi": 4,
    "p:trump": 8, "p:xi": 9, "p:putin": 8, "p:zelensky": 5, "p:netanyahu": 5, "p:takaichi": 6, "p:modi": 4, "p:powell": 7,
    "p:lagarde": 5, "p:ueda": 5, "p:macron": 4, "p:merz": 4, "p:musk": 4, "p:khamenei": 6, "p:guterres": 3, "p:huang": 4,
}
_COMPANY_POINTS = 6.0

_MEDIA_RE = _rx(
    r"\(video\)|\(podcast\)|\(audio\)|\(full\)|\bpodcast\b|\bnewsletter\b|\bepisode\b|\bbig take\b|\bodd lots\b|\bpower on\b|\bdaybreak\b|"
    r"\bbloomberg (?:news now|this weekend|businessweek daily|tech:|markets:|surveillance|open interest|the close)|\bballoon?ce of power\b|\bhorizons (?:middle|asia)|"
    r"\bthe asia trade\b|\bstock movers\b|\bcna now\b|\bft film\b|\bfirstft\b|\bshow \d|david rubenstein|\| insight\b|"
    r"\bcartoon\b|\bapod\b|\bquiz\b|\bcrossword\b|\bphotos? of the (?:day|week)\b|\bin pictures\b|世界进行时|特别节目|\bin charts\b")
_SUMMARY_MEDIA_RE = _rx(
    r"\b(?:speaks?|spoke|talks?|sat down|joins?|joined|tells?|discuss(?:es|ed)?|speaking|explains?|breaks? down) (?:with|to|on|bloomberg|the)\b.{0,80}\b(?:bloomberg|anchors?|hosts?)\b|"
    r"\bbloomberg'?s? .{0,60}\b(?:reports|speaks|joins|discusses|explains|has more|takes a look|breaks down)\b|\bon (?:this|today's) (?:episode|edition)\b|"
    r"\bon [\"']?(?:bloomberg|balance of power|the close|wall street week|insight with)|\bis a daily news program\b|\bin this (?:episode|interview|video)\b")
_ROUNDUP_RE = _rx(
    r"\bmarkets wrap\b|\bclosing bell\b|\blive (?:updates?|blog|news)\b|\blive:|: live\b|\bftse 100 live\b|\blatest (?:oil|news)\b|what to (?:know|watch|expect)|"
    r"\bweek (?:in review|ahead)\b|\bthings to know\b|\bstock futures today\b|\bkey takeaways\b|\bdecision guide\b|\bpreview\b|\bworld economy latest\b|\bother news\b|"
    r"\byear in (?:review|a word)\b|\bthe world this (?:year|week)\b|\bdaily news \d|每日|一周|盘点")
_OPINION_RE = _rx(
    r"^(?:commentary|opinion|analysis|editorial|letter|review|lex|the big read|cna explains|explainer|perspective)\b\s*[:|]|\|\s*(?:opinion|commentary|editorial)\b|"
    r"\bin my view\b|评论[:：]|社论|"
    r"^习言道|总书记关切事|总书记这样要求|谱新篇|(?:外交|考察)足迹|^(?:学习进行时|时政新闻眼|第一观察|镜观|东西问|国是直通车)|(?:时|锐|快|热|漫|网|述|短)评(?:[:：｜|丨]|$)|"
    r"^全球媒体聚焦|(?:学者|专家)[:：]|戳破.{0,24}谎言|暴露.{0,20}野心")
_QUESTION_RE = _rx(r"\?|？|^(?-i:Who|who)\b|^(?:why|how|what|when|where|is|are|can|could|will|should|does|do|did|has)\b|\b(?:here's (?:why|how|what)|explained|inside the|the (?:rise|fall|story|secret) of)\b|^inside\b|^meet\b")
_SPECULATIVE_RE = _rx(
    r"(?<!\bin )(?<!\bsince )(?<!\buntil )(?<!\bby )(?<!\bof )(?<!\blast )\bmay\b(?! \d)|\b(?:might|could|would|likely|unlikely|possible|possibly|(?<!-)expected|expects?|forecast(?:s)? (?:to|for)|poised|set (?:to|for)|due to|looms?|looming|"
    r"plans? to|planning|weigh(?:s|ing|ed)?|consider(?:s|ing|ed)?|mulls?|eyes|eyeing|seeks?|seeking|aims?|hopes? (?:to|for|that)|wants?|urges?|push(?:es|ing)? for|vow(?:s|ed)? to|should|demands|path to|jockey\w*|calls? (?:for|on)|proposes?|propos(?:al|ed)|"
    # "near a deal" is an expectation, "near the border" is a place.
    r"nears|nearing|(?:near|close to) (?:[\w-]+ ){0,3}(?:deals?|agreement|pact|accord|truce|ceasefire|end|completion|collapse|default|decision|settlement|brink|win|victory|launch|vote|high|low|naming|picking|signing|reaching|finali\w+)|in talks|talks on|ahead of|before expected|awaits?|bets|sees|seen|predicts?|outlook for|threatens?|warns? of|at risk of|fears? (?:of|that)|if\b|"
    r"in play|chance of|cements? case|case for|on course|keeps? .{0,20}(?:on course|in play|alive)|hints?|considering|exploring|explores|prepares? to|preparing|readies|draft|pitch(?:es)?|floats?|speculation|rumou?rs?)\b|将(?:于|在|会)|拟|或将|预计|有望|計画|検討")
# "Bank of X to raise rates" announces something that has not happened yet.
_INFINITIVE_RE = _rx(r"(?<!agree)(?<!agrees)(?<!agreed)(?<!vote)(?<!votes)(?<!voted)(?<!decides)(?<!decide)(?<!decided) to (?:raise|hike|cut|hold|lift|visit|meet|testify|speak|discuss|decide|vote)\b")
_SAYS_RE = _rx(
    r"\b(?:says?|said|tells?|told|thinks?|believes?|argues?|according to|warns?|sees)\b\s*(?:$|[,:|'\"])|,\s[^,]{2,60}\b(?:says?|sees|warns?|tells?)\b\s*\S*\s*\S*$|"
    r"^(?:(?! as | after | amid | while )[^,]){3,50}\b(?:says?|sees|thinks|warns|tells)\b|: (?-i:[A-Z][\w.'-]+(?: [A-Z][\w.'-]+){0,3})$|^(?-i:[A-Z][a-z]+(?: [A-Z][a-z]+)?): |^statement by|^remarks by|\binterview\b|\bspeech\b|采访|演讲|讲话|記者会")
_BREAKING_RE = _rx(r"^(?:breaking(?: news)?|urgent|just in|快讯|突发|速報)\s*[:：|-]\s*")
_SOURCING_RE = _rx(
    r",?\s*(?:sources? (?:say|said|says)|report(?:s)? (?:say|says|said)|(?:media|local) reports?|(?:[A-Z][\w.]+ ){1,3}(?:reports|says)|according to (?:sources|reports?)|internal memo shows|document shows|data shows?)\s*$|"
    r":\s*(?-i:[A-Z])[\w ]{0,30}(?:authority|agency|ministry|police|officials|government|data)\s*$|"
    r":\s*(?:report|sources|reports|police|minister|ministry|official|officials|state media|[A-Z][a-z]+ (?:Herald|Times|Post|News))\s*$|^exclusive\s*[-:]\s*")
_AUTHORITY_RE = _rx(
    r"\b(?:trump|xi|putin|zelensk\w*|netanyahu|eisenkot|takaichi|modi|macron|merz|burnham|rubio|hegseth|bessent|kremlin|white house|pentagon|foreign ministry|foreign minister|"
    r"defen[cs]e minister|president|prime minister|\bpm\b|government|ministry|police|army|military|officials?|authorities|state media|governor|un\b|who\b|iaea|nato|court|judge)\b.{0,30}\b(?:says?|said|tells?|announces?|confirms?)\b")
_RETROSPECT_RE = _rx(
    r"\b(?:a year (?:after|since|on)|years? (?:after|since|on|ago)|anniversary|looking back|remember(?:s|ing)|legacy|history of|decades? (?:after|later|ago)|turns \d+|obituary|dies at \d+)\b|周年|回顾|纪念|議事録|minutes of")
_LIFESTYLE_RE = _rx(
    r"\b(?:football|soccer|premier league|champions league|cricket|rugby|tennis|golf|nba|nfl|nhl|mlb|mls|f1|formula 1|motogp|moto2|olympic\w*|world cup|tour de france|test match|innings|wickets?|"
    r"midfielder|striker|goalkeeper|defender|quarterback|coach|manager says|hat-trick|semi-?finals?|play-?offs?|grand slam|biathlon|alpine skiing|pga|ufc|wrestl\w+|"
    r"arsenal|chelsea|liverpool|manchester (?:city|united)|man (?:city|united|utd)|tottenham|everton|aston villa|real madrid|barcelona's|juventus|inter milan|bayern|newcastle|fulham|sunderland|burnley|leeds|"
    r"bowled|batting|batsman|seamer|bowler|ashes|odi|t20|la28|(?:boxing day|melbourne|sydney|perth|brisbane|adelaide|day-night) test(?= |$)(?! (?:flight|launch|of|fire|firing|site|results?))|innings|rain-hit|(?<!firing )(?<!death )(?<!bomb )squad|transfer (?:embargo|window|deal|rights)|"
    r"actor|actress|singer|k-?pop|k-?drama|bts|concert|album|movies?|film festival|netflix series|celebrit\w+|influencer|fashion|recipes?|restaurants?|cocktails?|hotel guide|travel (?:trends|guide)|where to (?:eat|stay|go)|"
    r"skincare|skin|wellness|horoscope|dating|wedding|baby|pets?|zoo|video games?|gaming|grand theft auto|witcher|zelda|novelist|novels|author|museum|exhibition|castle|vogue|sports media|santa|christmas (?:show|shop|market)s?)\b|"
    r"演唱会|足球|体育")
# An attack at a concert is not concert news.
_GRAVE_RE = _rx(
    r"\b(?:attack(?:s|ed|ers?)?|gunm[ae]n|shooting|shot dead|kill(?:s|ed|ing)?|dead|dies|deaths?|bomb(?:s|ing|ed)?|explosions?|blast|stampede|crush|evacuat\w+|"
    r"hostages?|stabb\w+|outbreak|poison\w*|recall(?:s|ed)?|collapse[sd]?|nuclear|politburo|weapons?|ministers?|president|government)\b|"
    r"袭击|枪击|爆炸|踩踏|遇难|死亡|身亡|疏散|中毒|召回|坍塌|国务院|中共中央")
_LOCAL_RE = _rx(
    r"\b(?:jailed|fined|pleads? guilty|charged) .{0,60}\b(?:molest|toilet|drunk|theft|shop|taxi|condo|maid|scam|phone)|\b(?:tampines|geylang|jewel changi|ctebke|cte-bke|bke|hdb|orchard road|sentosa|bukit)\b|"
    r"\b(?:national lottery|school-level|council tax|parking)\b")

_ROUTINE_TITLE_RE = _rx(
    r"^(?:guidance|statutory guidance|form|decision|transparency data|official statistics|accredited official statistics|national statistics|research|corporate report|notice|"
    r"correspondence|foi release|promotional material|regulation|map|impact assessment|closed consultation|open consultation|consultation outcome|collection|detailed guide|"
    r"section 62a|intellectual property office|requests for opinions|certification officer|class \d medicines|field safety|designated standards|rpc statement|standard|"
    r"policy paper|independent report|international treaty|river thames|oil and gas|teacher misconduct|bluetongue)\b[^:]{0,40}:|"
    r"\b\d{7}/\d{4}\b|\bmanual$|travel advice$|service availability|\bvat notice\b|prices$|\bhow to\b|^(?:apply|check|register|pay|make|report|start|change|appeal|find|sign in|join|keeping|importing|trade with)\b|"
    r"^(?:curiosity blog|perseverance update|apod)\b|factsheet|questions and answers|^daily news \d|^opening remarks|^speech by|video message|courtesy call|"
    r"^\(research paper\)|^\(boj review\)|^jgbs?\b|auction result|treasury discount bills|\baccounts \(|\([a-z]{3}\.\)$|principal figures|"
    r"\bby (?:county|state\b|metropolitan)|\bfor (?:guam|puerto rico|american samoa|the cnmi|the u\.s\. virgin|the commonwealth of)|^local area|satellite account|"
    r"announces? (?:approval of application|termination of enforcement)|enforcement action with|dates for \d{4}|reappointed|advisory committee|invites? comment|"
    r"^secretary-general of asean|joint sectoral|steering committee|staff recognition|to host .{0,40}(?:meeting|roundtable|forum)|"
    r"審議会|検討会|分科会|議事録|開催案内|開催について|を開催します|採用情[報报]|募集情報|統計月報|調査の概況|結果の概況|の概況|速報|年報|月報|資料$|表彰|通知|手引|ガイドライン|内示|"
    r"例行记者会|出席.{0,30}(?:会议|论坛|活动|仪式)|座谈会|培训班|进修班|毕业典礼|调研|会见|工作推进会|工作部署会|现场会|表彰|国债.{0,10}(?:发行|招标)|发行.{0,20}国债|"
    r"不作调整$|青年科学家|棉花产量|价格变动情况$|的批复$|规划》|实施条例$|治理条例$|budget and accounting|视频通话|中标|招标|采购公告")
_ROUTINE_SOURCES = {
    "uk_government_government": 9.0, "nasa_news_releases": 4.0, "japan_mhlw_news": 5.0, "asean_secretariat_news": 7.0,
    "nvidia_newsroom_news": 6.0, "iaea_news_news": 6.0, "nist_news_news": 5.0, "who_africa_news": 5.0, "who_paho_news": 5.0,
}
_BASE = {
    KIND_EVENT: 17.0, KIND_DATA: 18.0, KIND_STATEMENT: 14.0, KIND_PREVIEW: 13.0, KIND_ANALYSIS: 12.0, KIND_OPINION: 7.0,
    KIND_ROUNDUP: 10.0, KIND_MEDIA: 7.0, KIND_LIFESTYLE: 3.0, KIND_ROUTINE: 2.0,
}
_FACTOR = {
    KIND_EVENT: 1.0, KIND_DATA: 1.0, KIND_STATEMENT: 0.55, KIND_PREVIEW: 0.65, KIND_ANALYSIS: 0.45, KIND_OPINION: 0.3,
    KIND_ROUNDUP: 0.5, KIND_MEDIA: 0.65, KIND_LIFESTYLE: 0.15, KIND_ROUTINE: 0.25,
}
_KIND_LABELS = {
    KIND_STATEMENT: "表态或访谈", KIND_PREVIEW: "预期或未落地", KIND_ANALYSIS: "分析或背景", KIND_OPINION: "评论", KIND_ROUNDUP: "综述或直播",
    KIND_MEDIA: "音视频栏目", KIND_LIFESTYLE: "体育娱乐生活", KIND_ROUTINE: "例行公文",
}

_NUMBER_WORDS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10,
                 "several": 4, "many": 8, "dozen": 12, "dozens": 30, "hundreds": 200, "thousands": 2000, "scores": 40,
                 "一": 1, "两": 2, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9, "十": 10, "数十": 30, "数百": 200, "数千": 2000, "数万": 20000}
_COUNT = r"(\d[\d,]*|one|two|three|four|five|six|seven|eight|nine|ten|several|many|dozens?|hundreds|thousands|scores)"
_NOT_PEOPLE = r"(?!\s*(?:million|billion|bn|mn|%|percent|years?|months?|days?|hours?|minutes?|jobs|deals?))"
_ZH_COUNT = r"(\d[\d,]*(?:\.\d+)?[万千百]?|[一二两三四五六七八九]?[十百千万]|[一二两三四五六七八九]|数十|数百|数千|数万)"
_ZH_DEAD = r"(?:死亡|遇难|丧生|身亡|遇害|死)"
_CASUALTY_RES = (
    _rx(rf"\b(?:kill(?:s|ed|ing)?|leav(?:es|ing)|left|claims?)\s+(?:at least |more than |over |nearly |about |some |up to )?{_COUNT}\b{_NOT_PEOPLE}"),
    _rx(rf"\b{_COUNT}{_NOT_PEOPLE}\s+(?:\w+\s+){{0,4}}?(?:killed|dead|die\b|died|feared dead|deaths)"),
    _rx(rf"\b{_COUNT}{_NOT_PEOPLE}\s+(?:\w+\s+){{0,3}}?(?:trapped|missing|feared)"),
    _rx(rf"(?:death toll|toll|deaths)\b.{{0,40}}?\b(?:to|at|reach(?:es|ed)?|hits|passes|exceeds|tops)\s+(?:at least |more than |over |nearly )?{_COUNT}\b"),
    re.compile(rf"{_ZH_COUNT}\s*(?:多|余)?(?:人|名[^，。；]{{0,12}}?|死)(?:死亡|遇难|丧生|身亡|遇害|失联|被困|\d+伤|(?=$|[，。；、 ]))"),
    re.compile(rf"(?:造成|致|导致|已致)[^，。；]{{0,10}}?{_ZH_COUNT}\s*(?:多|余)?(?:人|名)?[^，。；]{{0,10}}?{_ZH_DEAD}"),
    re.compile(rf"(?:死亡|遇难)(?:人数|者)?[^，。；]{{0,8}}?(?:升至|增至|达到?|为|超过?|已超)\s*{_ZH_COUNT}\s*(?:多|余)?人"),
)
_DEATH_CONTEXT_RE = _rx(r"\btrapped\b|\bmissing\b|\bkill|\bdead\b|\bdie[sd]?\b|\bdeaths?\b|\btoll\b|死亡|遇难|丧生|身亡|遇害|失联|被困|\d死|死\d")
_MONEY_RE = _rx(r"(?:US?\$|\$|€|£|¥|HK\$|S\$|A\$)\s?(\d[\d,]*(?:\.\d+)?)\s*(trillion|tn|billion|bn|million|mn|m\b)?|(\d[\d,]*(?:\.\d+)?)\s*(万亿|亿)(?:美元|元|欧元|日元|円)")
_PERCENT_RE = re.compile(r"(\d+(?:\.\d+)?)\s*(?:%|percent)")


_MAGNITUDE_RE = _rx(
    r"\b(?:first (?:time|since|in)|since (?:19|20)\d\d|(?:\d+|\w+)-year (?:high|low|peak)|record (?:high|low|jump|drop|fall|rise|pace|level)|unprecedented|historic|unexpectedly|surprise|shock|"
    r"biggest|largest|worst|deadliest|sweeping|landmark|extraordinary)\b|首次|历史性|创.{0,6}新(?:高|低)|罕见|史上")


# Headlines a technology reader would look for, whatever desk ran them.
_TECHNOLOGY_RE = _rx(
    r"\b(?-i:AI|AGI|GPU|HBM\d?\w*|LLMs?|EUV|DRAM|NAND|SpaceX|xAI)\b|\bartificial intelligence\b|\b(?:semi|super)conduct\w+|(?<!fish and )(?<!fish n )\bchip(?:s|maker\w*|making)?\b(?! (?:and|n) (?:dip|fish))|"
    r"(?<!Jean-)(?<!Jean )\b(?-i:OpenAI|Anthropic|DeepMind|DeepSeek|ChatGPT|Claude|Gemini|Llama|Copilot|Grok|Mistral|Hugging Face|Perplexity|Scale AI|CoreWeave|Palantir|Databricks)\b|"
    r"\b(?-i:Nvidia|NVIDIA|TSMC|ASML|AMD|Intel|Qualcomm|Broadcom|Arm Holdings|SK [Hh]ynix|Micron|SMIC|Huawei|Foxconn|Hon Hai)\b(?! (?:shows|suggests|reports?|officials?|agenc\w+|chiefs?|sources?|committee|assessment))|"
    r"\b(?-i:Google|Alphabet|Microsoft|Apple|Meta|Amazon|AWS|Tesla|Tencent|Alibaba|ByteDance|TikTok|Baidu|Xiaomi|Oracle|Salesforce|Starlink|Blue Origin)\b(?! (?:harvest|orchards?|juice|pie|cider|growers?|Martin))|"
    r"\b(?:quantum (?:comput\w+|chip|startup)|robot(?:s|ics|axis?)?|humanoid|self-driving|autonomous (?:vehicle|driving|car)s?|data cent(?:er|re)s?|cloud (?:computing|service|outage|provider)s?|"
    r"supercomputer|satellites?|rockets?|spacecraft|lunar lander|fusion (?:energy|reactor|power)|gene editing|crispr|biotech|smartphones?|iphone|android|operating system|software|open[- ]source|"
    r"startups?|cyber\w*|hack(?:ers?|ed|ing)?|ransomware|vulnerabilit\w+|zero-day|malware|data breach|encryption|algorithm|5g|6g|solid-state batter\w+|ev batter\w+)\b|"
    r"人工智能|大模型|智能体|芯片|半导体|晶圆|光刻|存储器|算力|数据中心|量子|机器人|自动驾驶|智能驾驶|卫星|火箭|航天器|探测器|开源(?!节流)|操作系统|(?:安全|软件|系统|零日|高危)漏洞|漏洞(?:利用|攻击|修复)|黑客|勒索软件|数据泄露|"
    r"英伟达|台积电|华为|中芯|英特尔|高通|微软|谷歌|苹果公司|特斯拉|字节跳动|腾讯|阿里云|小米|生成式|人形|脑机|核聚变|基因编辑")
_NOT_TECHNOLOGY_RE = _rx(
    r"\brockets? (?:fire|attacks?|barrages?|strikes?|launchers?|hits?|fired|lands?|injur\w+|kill\w*)|\b(?:fires?|fired|launch\w*|barrage of|volley of) (?:\w+ ){0,3}rockets? (?:at|into|from|toward\w*|on|over)\b|"
    r"\bsatellite (?:images?|imagery|photos?|pictures?|state|town|city)\b|\bhacked to (?:death|pieces)\b|\bhack\w* .{0,20}\b(?:machete|axe|knife)|"
    r"\bamazon (?:rainforest|river|basin|jungle|deforestation|tribe\w*)|\bin the amazon\b|火箭弹|卫星(?:图像|照片|影像|城)|苹果(?:汁|价格|种植|产量)")


def technology_subject(title: str) -> bool:
    """Names are matched after phrases that only borrow a technical word."""
    return _TECHNOLOGY_RE.search(_NOT_TECHNOLOGY_RE.sub(" ", normalize_text(title))) is not None


# The fallback for headlines no model has read.
_MARKETS_RE = _rx(
    r"\b(?:stocks?|shares|equit(?:y|ies)|bonds?|gilts?|yields?|treasur(?:y|ies)|interest rates?|rate (?:hike|cut|rise|decision)s?|inflation|(?-i:CPI|PCE|PPI|GDP|PMI|IPO|ETFs?|FOMC|Fed|ECB|BOJ|BoJ|BOE|BoE|PBOC|SEC)|"
    r"central bank|federal reserve|monetary policy|wall street|nasdaq|(?-i:Dow|Nikkei|Kospi|Hang Seng|S&P 500|Stoxx)|earnings|payrolls|jobless|unemployment|recession|currenc(?:y|ies)|dollar|yen|yuan|euro zone|"
    r"brent|crude|oil prices?|gold price|bitcoin|hedge funds?|investors?|markets? (?:rally|rout|crash|sell-?off|slump)|buyback|dividend|debt ceiling|credit rating|lender|banking crisis)\b|"
    r"央行|美联储|加息|降息|降准|利率|通胀|股市|股价|股指|恒指|港股|美股|纳指|标普|道指|上证|沪指|国债|债券|债市|收益率|汇率|人民币|美元|日元|原油|油价|金价|比特币|财报|市值|上市|回购|证监会|港交所|金管局|外汇|融资|财政|物价|(?-i:CPI|PCE|PPI|PMI|GDP|LPR|IPO|ETF)|就业人数|失业率")


def market_subject(title: str) -> bool:
    return _MARKETS_RE.search(normalize_text(title)) is not None


def news_section(titles: Sequence[str], subjects: Sequence[str] = ()) -> str:
    """Where an event belongs: ``markets``, ``technology`` or plain ``news``.

    What the first look said about its reports counts; the word lists speak for
    reports it has not read.
    """
    votes = [subject for subject in subjects if subject]
    if not votes:
        distinct = list(dict.fromkeys(titles))
        votes = ["technology" if technology_subject(title) else "markets" if market_subject(title) else "other" for title in distinct]
    for section in ("markets", "technology"):
        if 2 * votes.count(section) > len(votes):
            return section
    return "news"


_COURT_RE = _rx(r"\b(?:trial|acquit\w*|sentenc\w*|convict\w*|prosecut\w*|verdict|indict\w*|court (?:rules|upholds|jails|clears|hears))\b|判刑|受审|获刑")


_ZH_UNITS = {"十": 10, "百": 100, "千": 1000, "万": 10000}


def _count(value: str) -> int:
    value = value.casefold().replace(",", "")
    if value.isdigit():
        return int(value)
    if value in _NUMBER_WORDS:
        return _NUMBER_WORDS[value]
    if value and value[-1] in _ZH_UNITS:
        head = value[:-1]
        try:
            return int((float(head) if head[:1].isdigit() else _NUMBER_WORDS.get(head, 1) if head else 1) * _ZH_UNITS[value[-1]])
        except ValueError:
            return 0
    return 0


def extract_casualties(text: str) -> int:
    """Largest explicitly stated death count; zero when none is stated."""
    if _DEATH_CONTEXT_RE.search(text) is None:
        return 0
    best = 0
    for expression in _CASUALTY_RES:
        for match in expression.finditer(text):
            stated = match.group(1)
            if best and not any(char.isdigit() for char in stated):
                continue  # "24 killed, dozens missing" states one number
            number = _count(stated)
            # "2020 blast dead" names a year; "2,000 people dead" and "2000 people" do not.
            if stated.isdigit() and 1900 <= number <= 2100 and not re.match(
                    r"\s*(?:people|civilians|soldiers|troops|migrants|人|名|多人|余人)", text[match.end(1):]):
                continue
            best = max(best, number)
    return min(best, 1_000_000)


def largest_amount_usd_billions(text: str) -> float:
    """Rough magnitude of the largest money amount, in billions of dollars."""
    best = 0.0
    for match in _MONEY_RE.finditer(text):
        symbol = match.group(0)[:3]
        if match.group(1):
            value = float(match.group(1).replace(",", ""))
            unit = (match.group(2) or "").casefold()
            scale = {"trillion": 1000.0, "tn": 1000.0, "billion": 1.0, "bn": 1.0}.get(unit, 0.001 if unit else 1e-9)
            if symbol.startswith("¥"):
                scale /= 150
        else:
            value = float(match.group(3).replace(",", ""))
            scale = 1000.0 if match.group(4) == "万亿" else 0.1
            scale /= 7 if "元" in match.group(0) and "美元" not in match.group(0) else 1
        best = max(best, value * scale)
    return best


def _state_speaks(title: str) -> bool:
    """"Iran says four tankers on fire" reports a claim by a state, not a pundit."""
    match = re.match(r"^((?:[\w.'-]+ ){0,3}[\w.'-]+?) (?:says?|said|confirms?|announces?)\b", title, re.IGNORECASE)
    if match is None:
        return False
    names = extract_features(match.group(1))
    return bool(names.names) and all(token[:2] in {"c:", "o:"} for token in names.tokens)


_WORD_RE = re.compile(r"[^\W_]+")
_CJK_RE = re.compile(r"[\u3400-\u9fff\u3040-\u30ff\uac00-\ud7af]")
_SIDE_CLAUSE_RE = re.compile(r"[,;，；]\s|\s(?:as|after|ahead of|on|amid|despite|while)\s", re.IGNORECASE)


# "Oil Futures Edge Up As U.S. Strike on Cuba Adds Some Risk" is news about oil: what stands
# behind "as" or "after" happened before and has its own reports.
_MARKET_MOVE_RE = re.compile(
    r"^(?:[\w.&'’%-]+\s+){0,3}?(?:stocks?|shares|equit(?:y|ies)|markets?|futures|oil|crude|brent|wti|gold|silver|bonds?|gilts?|yields?|treasur(?:y|ies)|dollar|"
    r"yen|euro|sterling|pound|yuan|bitcoin|s&p(?: 500)?|nasdaq|dow|nikkei|topix|kospi|hang seng|ftse|stoxx|dax|wall street)\b(?:\s+[\w.&'’%-]+){0,4}?\s+"
    r"(?:edges?|edged|ris(?:es?|ing)|rose|gains?|gained|climbs?|climbed|adds?|jumps?|jumped|surges?|surged|soars?|rall(?:y|ies|ied)|advances?|rebounds?|"
    r"falls?|fell|falling|drops?|dropped|slips?|slipped|slides?|slid|sinks?|tumbles?|tumbled|declines?|dips?|retreats?|plunges?|plunged|weakens?|strengthens?|"
    r"firms?|eases?|steady|steadies|mixed|higher|lower|flat|little changed|holds?|reach(?:es)?|near|consolidates?|fluctuates?|wavers?)\b|"
    r"^.{0,8}?(?:油价|原油|布油|美股|港股|A股|日股|欧股|亚股|股市|股指|金价|黄金|美元|日元|欧元|人民币|美债|国债|期货)[^，,；;。]{0,12}?(?:涨|跌|升|降|走强|走弱|下挫|反弹|收高|收低|震荡|承压)",
    re.IGNORECASE)
_BACKGROUND = 0.3


def _market_move(title: str) -> str:
    """The part of a headline that tells how a market moved, without the reason; empty for any other headline."""
    if not _MARKET_MOVE_RE.search(title):
        return ""
    reason = _SIDE_CLAUSE_RE.search(title)
    return title[:reason.start()] if reason is not None else title


def _main_clause(title: str) -> str:
    """"Fed raises rates, predicts another 50 points" reports a decision; the
    talk about the future stands beside it."""
    for match in _SIDE_CLAUSE_RE.finditer(title):
        head = title[:match.start()]
        if len(head.split()) >= 4 or len(_CJK_RE.findall(head)) >= 8:
            return head
    return title


def _kind(title: str, summary: str, source_id: str, tier: str) -> str:
    title = _SOURCING_RE.sub("", _BREAKING_RE.sub("", title))
    if _LIFESTYLE_RE.search(title) and not _GRAVE_RE.search(title):
        return KIND_LIFESTYLE
    if _MEDIA_RE.search(title):
        return KIND_MEDIA
    if tier == "primary" and _ROUTINE_TITLE_RE.search(title):
        return KIND_ROUTINE
    if _OPINION_RE.search(title):
        return KIND_OPINION
    if _ROUNDUP_RE.search(title):
        return KIND_ROUNDUP
    if _QUESTION_RE.search(title):
        return KIND_ANALYSIS
    main = _main_clause(title)
    if _SPECULATIVE_RE.search(main) or _INFINITIVE_RE.search(main):
        return KIND_PREVIEW
    if _SAYS_RE.search(title) and not _AUTHORITY_RE.search(title) and not _state_speaks(title):
        return KIND_STATEMENT
    if _SUMMARY_MEDIA_RE.search(summary[:400]):
        return KIND_MEDIA
    return KIND_EVENT


# War is declared on a country; on seaweed, plastic bags or inflation it is a figure of speech.
_WAR_ON_RE = re.compile(r"\b(?:declares?|declared) war (?:on|against) ([^,;:]{2,60})", re.IGNORECASE)
_QUAKE_RE = _rx(r"\b(?:M|magnitude|mag\.?)[ -]?((?:7|8|9)\.\d)\b|\b((?:7|8|9)\.\d)[- ]magnitude\b|((?:7|8|9)\.\d)\s*(?:级|級).{0,6}(?:地震|强震)|マグニチュード((?:7|8|9)\.\d)")


def _literal_war(text: str) -> str:
    def plain(match: re.Match[str]) -> str:
        return match.group(0) if any(name.startswith("c:") for name in extract_features(match.group(1)).names) else f"campaign against {match.group(1)}"
    return _WAR_ON_RE.sub(plain, text)


def assess_news(title: str, summary: str = "", *, source_id: str = "", publisher: str = "",
                source_tier: str = "secondary", prior: int = 3,
                coverage: CoverageModel | None = None) -> NewsAssessment:
    """Assess one report from its own words. Deterministic and side-effect free."""
    title = _literal_war(normalize_text(title))
    summary = _literal_war(normalize_text(summary)[:1200])
    kind = _kind(title, summary, source_id, source_tier)
    stated_deaths = extract_casualties(title)
    if stated_deaths >= FACT_CASUALTIES and kind in {KIND_LIFESTYLE, KIND_PREVIEW, KIND_STATEMENT, KIND_ROUNDUP}:
        # A counted loss of life is a fact whoever reports it and wherever it
        # happened: a crush at a concert is not entertainment news.
        kind = KIND_EVENT
    # A primary source rarely repeats its own name in the headline.
    subject = f"{title} ({publisher})" if source_tier == "primary" and publisher else title
    tokens = " ".join(extract_features(subject).tokens)
    lead = summary[:260]
    lead_tokens = " ".join(extract_features(lead).tokens)
    reasons: list[str] = []

    foreground = _market_move(title)
    foreground_tokens = " ".join(extract_features(foreground).tokens) if foreground else ""
    hits: dict[str, tuple[float, _Impact]] = {}
    in_court = bool(_COURT_RE.search(title))
    for impact in _IMPACTS:
        if in_court and impact.label == "战争或停火":
            continue  # a trial about last year's coup is not a coup
        in_title = bool((impact.text and impact.text.search(title)) or (impact.tokens and impact.tokens.search(tokens)))
        in_lead = not in_title and bool(
            (impact.text and impact.text.search(lead)) or (impact.tokens and impact.tokens.search(lead_tokens)))
        if in_title or in_lead:
            points = impact.points * (1.0 if in_title else 0.4)
            if foreground and not ((impact.text and impact.text.search(foreground)) or (impact.tokens and impact.tokens.search(foreground_tokens))):
                points *= _BACKGROUND
            if impact.label not in hits or hits[impact.label][0] < points:
                hits[impact.label] = (points, impact)
    ordered = sorted(hits.values(), key=lambda item: (-item[0], item[1].label))
    if "领导层更替" in hits and not any(name[:2] in {"c:", "o:", "p:"} for name in extract_features(subject).names):
        # A company naming its president is not a change of government.
        points, impact = hits["领导层更替"]
        ordered = sorted(((points * 0.3, impact) if item[1] is impact else item for item in ordered),
                         key=lambda item: (-item[0], item[1].label))
    impact_points = sum(points * weight for (points, _), weight in zip(ordered, (1.0, 0.35, 0.15), strict=False))
    reasons.extend(impact.label for _, impact in ordered[:3])

    casualties = stated_deaths or extract_casualties(lead)
    if casualties:
        boost = min(38.0, 4.0 + 13.0 * math.log10(1 + casualties))
        impact_points = max(impact_points, boost) + 0.35 * min(impact_points, boost)
        reasons.append(f"伤亡 {casualties} 人")
    quake = _QUAKE_RE.search(title)
    if quake is not None:
        # The scale is logarithmic: 8 is a different disaster from 7.
        impact_points += 14.0 * (float(next(filter(None, quake.groups()))) - 7.0)
    amount = max(largest_amount_usd_billions(title), 0.6 * largest_amount_usd_billions(lead))
    if amount >= 1.0:
        impact_points += min(14.0, 4.0 + 5.0 * math.log10(amount))
        reasons.append("大额资金")

    if _MAGNITUDE_RE.search(title):
        impact_points += 5.0
        reasons.append("罕见程度")

    names = extract_features(subject).names
    actor = sorted((_ACTOR_POINTS.get(name, _COMPANY_POINTS if name.startswith("b:") else 2.0) for name in names), reverse=True)
    actor_points = min(16.0, sum(points * weight for points, weight in zip(actor, (1.0, 0.5, 0.25), strict=False)))
    if actor_points >= 8:
        reasons.append("涉及主要国家、机构或企业")

    factor = _FACTOR[kind]
    salience = _BASE[kind] + factor * (impact_points + 0.75 * actor_points)
    if impact_points == 0:
        salience -= 4.0  # an unremarkable headline is minor whoever is named
    if coverage is not None and kind not in {KIND_LIFESTYLE, KIND_ROUTINE}:
        learned = coverage.score(title)
        salience += COVERAGE_WEIGHT * learned
        if learned >= 1.0:
            reasons.append("近期多家媒体关注的主题")
    if _RETROSPECT_RE.search(title):
        salience *= 0.55
        reasons.append("回顾或纪念")
    if _LOCAL_RE.search(title):
        salience *= 0.5
        reasons.append("本地琐事")
    if source_tier == "primary":
        salience += (prior - 3) * 2.0
        salience -= _ROUTINE_SOURCES.get(source_id, 0.0)
        if kind == KIND_EVENT and impact_points == 0:
            salience -= 4.0
    elif source_tier == "social":
        salience *= 0.8
    if kind in _KIND_LABELS:
        reasons.append(_KIND_LABELS[kind])

    urgency = max((impact.urgency for points, impact in ordered if points >= 10), default=2)
    if casualties >= 20:
        urgency = max(urgency, 4)
    realized = kind in {KIND_EVENT, KIND_DATA, KIND_MEDIA, KIND_ROUTINE} and not _RETROSPECT_RE.search(title)
    if not realized:
        urgency = min(urgency, 3)
    topic = ordered[0][1].topic if ordered and ordered[0][0] >= 10 else None
    return NewsAssessment(
        salience=round(max(0.0, min(100.0, salience)), 2), urgency=urgency, kind=kind, realized=realized,
        topic=topic, reasons=tuple(dict.fromkeys(reasons)), casualties=casualties,
    )


# --- event level -----------------------------------------------------------

@dataclass(frozen=True, slots=True)
class ReportSignal:
    """What the event-level score needs from one report."""

    salience: float
    publisher: str
    published_at: int
    kind: str = KIND_EVENT
    source_tier: str = "secondary"
    title: str = ""




def _headline_shape(title: str) -> frozenset[str]:
    text = title.casefold()
    if len(_CJK_RE.findall(text)) >= 6:
        compact = "".join(_WORD_RE.findall(text))
        return frozenset(compact[index:index + 2] for index in range(len(compact) - 1))
    return frozenset(word for word in _WORD_RE.findall(text) if len(word) >= 3)


def independent_voices(reports: Sequence[tuple[str, str]]) -> float:
    """How many newsrooms stand behind an event, from (publisher, headline).

    Papers that print the same agency story under the same headline chose it,
    which says something about importance, but they did not check it again. Each
    further one counts half.
    """
    shapes: dict[str, set[frozenset[str]]] = {}
    for publisher, title in reports:
        name = publisher.strip().casefold()
        if name:
            shapes.setdefault(name, set()).add(_headline_shape(title))
    voices: list[set[frozenset[str]]] = []
    for name in sorted(shapes):
        own = {shape for shape in shapes[name] if len(shape) >= 4}
        joined = [voice for voice in voices if any(
            5 * len(left & right) >= 4 * len(left | right) for left in own for right in voice)]
        for voice in joined:
            voices.remove(voice)
            own |= voice
        voices.append(own)
    return len(voices) + 0.5 * (len(shapes) - len(voices))


# Weight of independent confirmation by number of voices, linear in between.
_CORROBORATION = ((1.0, 0.0), (2.0, 9.0), (3.0, 16.0), (4.0, 21.0), (5.0, 24.0))


def corroboration_points(voices: float) -> float:
    for (left, low), (right, high) in zip(_CORROBORATION, _CORROBORATION[1:]):
        if voices <= right:
            return low + (high - low) * max(0.0, voices - left) / (right - left)
    return _CORROBORATION[-1][1]


def event_salience(reports: "list[ReportSignal] | tuple[ReportSignal, ...]") -> tuple[float, tuple[str, ...]]:
    """Combine the strongest report with independent corroboration.

    Editors at separate publishers choosing the same story is the best
    language-independent evidence of importance available, so it carries real
    weight. Repeats by one publisher add only a little.
    """
    substantive = [report for report in reports if report.kind not in {KIND_LIFESTYLE, KIND_ROUTINE}]
    if not substantive:
        return max((report.salience for report in reports), default=0.0), ()
    ranked = sorted((report.salience for report in substantive), reverse=True)
    strongest = ranked[0]
    # A solitary outlier score is damped by the rest of its own event.
    support = sum(ranked[:3]) / min(3, len(ranked))
    base = 0.75 * strongest + 0.25 * support
    publishers = {report.publisher.strip().casefold() for report in substantive if report.publisher.strip()}
    corroboration = corroboration_points(independent_voices([(report.publisher, report.title) for report in substantive]))
    volume = min(9.0, 3.0 * math.log2(max(1, len(substantive))))
    reasons = []
    if len(publishers) >= 2:
        reasons.append(f"{len(publishers)} 家独立媒体报道")
    if len(substantive) >= 5:
        reasons.append(f"持续报道 {len(substantive)} 篇")
    return round(min(100.0, base + corroboration + volume), 2), tuple(reasons)


class EventSalienceAggregate:
    """SQLite aggregate so list pages rank exactly like the live event pool."""

    def __init__(self) -> None:
        self.signals: list[ReportSignal] = []

    def step(self, salience: float, publisher: str, published_at: int, kind: str, source_tier: str, title: str) -> None:
        self.signals.append(ReportSignal(
            float(salience), str(publisher or ""), int(published_at), str(kind), str(source_tier), str(title or "")))

    def finalize(self) -> float:
        return event_salience(self.signals)[0]
