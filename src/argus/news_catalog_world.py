"""Second part of the reviewed catalogue: broad coverage added in December 2026.

Selection and evidence are documented in docs/SOURCES.md. Every entry was read
by the collector itself from the production host on the verification date.
"""

from __future__ import annotations

from urllib.parse import urlsplit

from .content import ContentPolicy
from .news_catalog_types import AccessModel, IntegrationMode, NewsFeedTemplate, NewsSourceEntry

VERIFIED_ON = "2026-12-27"
_DAY = 86400


def _outlet(identifier: str, publisher: str, *feeds: tuple[str, str, str], hosts: tuple[str, ...] = (), region: str = "GLOBAL",
            topic: str = "world", access: AccessModel = AccessModel.PUBLIC, importance: int = 3, notes: str = "",
            max_age_days: int = 3) -> NewsSourceEntry:
    """A newsroom: feed metadata and the original link only."""
    return NewsSourceEntry(
        identifier, publisher, f"https://{hosts[0] if hosts else urlsplit(feeds[0][2]).hostname}/", access, IntegrationMode.VERIFIED_RSS,
        tuple(NewsFeedTemplate(feed_id, label, label, url, tuple(dict.fromkeys((urlsplit(url).hostname or "", *hosts))), max_age_days * _DAY)
              for feed_id, label, url in feeds),
        feeds[0][2], notes or "官方 RSS，只保存标题、摘要和原文链接。", verified_on=VERIFIED_ON, region=region, source_tier="secondary",
        default_importance=importance, topic=topic)


def _authority(identifier: str, publisher: str, *feeds: tuple[str, str, str], hosts: tuple[str, ...] = (), region: str = "GLOBAL",
               topic: str = "policy", notes: str = "", max_age_days: int = 90, full_text: bool = True) -> NewsSourceEntry:
    """A first-party feed of an institution."""
    return NewsSourceEntry(
        identifier, publisher, f"https://{urlsplit(feeds[0][2]).hostname}/", AccessModel.PUBLIC, IntegrationMode.VERIFIED_RSS,
        tuple(NewsFeedTemplate(feed_id, label, label, url, tuple(dict.fromkeys((urlsplit(url).hostname or "", *hosts))), max_age_days * _DAY)
              for feed_id, label, url in feeds),
        feeds[0][2], notes or "机构官方 RSS，一手来源。", verified_on=VERIFIED_ON,
        content_policy=(ContentPolicy.PUBLIC_DOCUMENT if full_text else ContentPolicy.FEED_METADATA_ONLY).value,
        region=region, source_tier="primary", default_importance=4, topic=topic)


def _notices(identifier: str, publisher: str, url: str, *prefixes: str, region: str = "CN", topic: str = "policy", notes: str = "",
             hosts: tuple[str, ...] = ()) -> NewsSourceEntry:
    """An official HTML list whose dates stand beside the links."""
    return NewsSourceEntry(
        identifier, publisher, url, AccessModel.PUBLIC, IntegrationMode.VERIFIED_OFFICIAL_LIST,
        (NewsFeedTemplate("announcements", "最新公告", topic, url, tuple(dict.fromkeys(
            (urlsplit(url).hostname or "", *hosts, *(urlsplit(item).hostname or "" for item in prefixes)))), 90 * _DAY,
            article_url_prefixes=prefixes, index_format="html_dated"),),
        url, notes or "直接监测官方公告列表。", verified_on=VERIFIED_ON, content_policy=ContentPolicy.PUBLIC_DOCUMENT.value,
        region=region, source_tier="primary", default_importance=4, topic=topic)


def _index(identifier: str, publisher: str, index_format: str, *feeds: tuple[str, str, str, str], topic: str = "world",
           notes: str = "") -> NewsSourceEntry:
    """A Chinese newsroom without a feed: the headlines of its public index page."""
    return NewsSourceEntry(
        identifier, publisher, f"https://{urlsplit(feeds[0][2]).hostname}/", AccessModel.PUBLIC, IntegrationMode.VERIFIED_OFFICIAL_LIST,
        tuple(NewsFeedTemplate(feed_id, label, label, url, tuple(dict.fromkeys((urlsplit(url).hostname or "", urlsplit(prefix).hostname or ""))),
                               3 * _DAY, article_url_prefixes=(prefix,), index_format=index_format)
              for feed_id, label, url, prefix in feeds),
        feeds[0][2], notes, verified_on="2026-12-28", region="CN", source_tier="secondary", default_importance=3, topic=topic)


def _board(identifier: str, publisher: str, board_format: str, *feeds: tuple[str, str, str], region: str = "CN", notes: str = "") -> NewsSourceEntry:
    """A public hot list: what people talk about, not a news source."""
    return NewsSourceEntry(
        identifier, publisher, f"https://{urlsplit(feeds[0][2]).hostname}/", AccessModel.PUBLIC, IntegrationMode.VERIFIED_HOT_BOARD,
        tuple(NewsFeedTemplate(feed_id, label, label, url, (urlsplit(url).hostname or "",), index_format=board_format)
              for feed_id, label, url in feeds),
        feeds[0][2], notes or "平台公开热榜，免登录可见；只记录标题、简介、名次和链接。", verified_on=VERIFIED_ON, region=region,
        source_tier="social", default_importance=2, topic="society")


WORLD_ENTRIES: tuple[NewsSourceEntry, ...] = (
    # --- hot lists -------------------------------------------------------------
    _board("hot_baidu", "百度热搜", "baidu", ("realtime", "热搜", "https://top.baidu.com/board?tab=realtime"),
           notes="带百字以内的事件简介，是判断社会热点最有用的一家。"),
    _board("hot_toutiao", "头条热榜", "toutiao", ("board", "热榜", "https://www.toutiao.com/hot-event/hot-board/?origin=toutiao_pc")),
    _board("hot_zhihu", "知乎热榜", "zhihu", ("board", "热榜", "https://api.zhihu.com/topstory/hot-list"),
           notes="问题与背景摘要，社会纠纷和校园、职场议题最集中。"),
    _board("hot_douyin", "抖音热点", "douyin", ("board", "热点榜", "https://www.iesdouyin.com/web/api/v2/hotsearch/billboard/word/")),
    _board("hot_tieba", "贴吧热议", "tieba", ("board", "热议榜", "https://tieba.baidu.com/hottopic/browse/topicList")),
    _board("hot_thepaper", "澎湃热榜", "thepaper", ("board", "热榜", "https://cache.thepaper.cn/contentapi/wwwIndex/rightSidebar")),
    _board("hot_tencent", "腾讯新闻热榜", "tencent", ("board", "热榜", "https://r.inews.qq.com/gw/event/hot_ranking_list?page_size=50"),
           notes="按阅读量重新排序，跳过前十条编辑推荐。"),
    _board("hot_bluesky", "Bluesky 趋势", "bluesky",
           ("trending", "Trending", "https://public.api.bsky.app/xrpc/app.bsky.unspecced.getTrendingTopics?limit=25"), region="GLOBAL",
           notes="国外公众讨论话题，带一句说明。X 与 Reddit 不接受匿名自动读取。"),
    _board("hot_new_york_times", "纽约时报最多阅读", "rss_rank",
           ("most_viewed", "Most viewed", "https://rss.nytimes.com/services/xml/rss/nyt/MostViewed.xml"), region="US"),
    _board("hot_google_trends", "谷歌趋势", "google_trends", ("us", "美国", "https://trends.google.com/trending/rss?geo=US"),
           ("gb", "英国", "https://trends.google.com/trending/rss?geo=GB"), ("jp", "日本", "https://trends.google.com/trending/rss?geo=JP"),
           region="GLOBAL"),
    # --- international newsrooms ---------------------------------------------
    _outlet("bbc", "BBC News", ("world", "World", "https://feeds.bbci.co.uk/news/world/rss.xml"),
            hosts=("www.bbc.co.uk", "www.bbc.com"), region="EUROPE"),
    _outlet("al_jazeera", "Al Jazeera", ("all", "All news", "https://www.aljazeera.com/xml/rss/all.xml"), region="MIDDLE_EAST",
            notes="中东、非洲冲突的首要补充：过去 30 天 EOS 漏掉的重要冲突事件多由它报道。"),
    _outlet("guardian", "The Guardian", ("world", "World", "https://www.theguardian.com/world/rss"), region="EUROPE"),
    _outlet("france24", "France 24", ("english", "English", "https://www.france24.com/en/rss"), region="EUROPE",
            notes="大量采用法新社稿件；法新社、路透社和美联社的官方入口不接受自动读取。"),
    _outlet("deutsche_welle", "Deutsche Welle", ("top", "Top stories", "https://rss.dw.com/rdf/rss-en-top"),
            hosts=("www.dw.com", "p.dw.com"), region="EUROPE"),
    _outlet("npr", "NPR", ("world", "World", "https://feeds.npr.org/1004/rss.xml"), hosts=("www.npr.org",), region="NORTH_AMERICA"),
    _outlet("straits_times", "The Straits Times", ("world", "World", "https://www.straitstimes.com/news/world/rss.xml"),
            ("asia", "Asia", "https://www.straitstimes.com/news/asia/rss.xml"), region="SOUTHEAST_ASIA",
            notes="及时转载路透、法新、彭博稿件，补通讯社缺口。"),
    _outlet("the_hindu", "The Hindu", ("international", "International", "https://www.thehindu.com/news/international/feeder/default.rss"),
            region="OTHER", notes="南亚与全球通讯社稿件；候选中对 EOS 补充最多。"),
    _outlet("anadolu", "Anadolu Agency", ("world", "World", "https://www.aa.com.tr/en/rss/default?cat=world"), region="MIDDLE_EAST",
            notes="土耳其国家通讯社，覆盖中东、高加索、非洲；涉土耳其内容注意立场。"),
    _outlet("middle_east_eye", "Middle East Eye", ("all", "All", "https://www.middleeasteye.net/rss"), region="MIDDLE_EAST"),
    _outlet("kyiv_independent", "The Kyiv Independent", ("news", "News", "https://kyivindependent.com/news-archive/rss/"), region="EUROPE",
            notes="俄乌战事现场报道；乌方视角。"),
    _outlet("africanews", "Africanews", ("all", "All", "https://www.africanews.com/feed/rss"), region="AFRICA"),
    _outlet("mercopress", "MercoPress", ("all", "South Atlantic", "https://en.mercopress.com/rss/"), region="SOUTH_AMERICA", max_age_days=7),
    # --- East Asia -----------------------------------------------------------
    _outlet("south_china_morning_post", "South China Morning Post", ("china", "China", "https://www.scmp.com/rss/4/feed"),
            ("world", "World", "https://www.scmp.com/rss/5/feed"), ("business", "Business", "https://www.scmp.com/rss/92/feed"), region="CN", access=AccessModel.MIXED),
    _outlet("yonhap", "Yonhap News Agency", ("english", "English", "https://en.yna.co.kr/RSS/news.xml"), region="EAST_ASIA"),
    _outlet("focus_taiwan", "Focus Taiwan", ("english", "English", "https://feeds.feedburner.com/rsscna/engnews"),
            hosts=("focustaiwan.tw",), region="EAST_ASIA", notes="中央社英文，台海与半导体。"),
    _outlet("nikkei_asia", "Nikkei Asia", ("all", "Asia", "https://asia.nikkei.com/rss/feed/nar"), region="EAST_ASIA", topic="economy",
            access=AccessModel.SUBSCRIPTION, max_age_days=0, notes="亚洲商业与供应链。Feed 不带时间，以首次看到为准。"),
    _outlet("rthk", "香港电台", ("greater_china", "大中华", "https://rthk9.rthk.hk/rthk/news/rss/c_expressnews_greaterchina.xml"),
            ("international", "国际", "https://rthk9.rthk.hk/rthk/news/rss/c_expressnews_cinternational.xml"),
            ("finance", "财经", "https://rthk9.rthk.hk/rthk/news/rss/c_expressnews_cfinance.xml"),
            hosts=("news.rthk.hk",), region="CN", max_age_days=7),
    _outlet("china_news_service", "中国新闻网", ("china", "国内", "https://www.chinanews.com.cn/rss/china.xml"),
            ("world", "国际", "https://www.chinanews.com.cn/rss/world.xml"), ("finance", "财经", "https://www.chinanews.com.cn/rss/finance.xml"),
            region="CN"),
    _index("zaobao", "联合早报", "html_dated",
           ("china", "中国", "https://www.zaobao.com.sg/realtime/china", "https://www.zaobao.com.sg/news/china/"),
           ("world", "国际", "https://www.zaobao.com.sg/realtime/world", "https://www.zaobao.com.sg/news/world/"),
           notes="公开的即时新闻页，只存标题和链接；日期只到天，以首次看到为准。"),
    _index("huanqiu", "环球网", "huanqiu",
           ("world", "国际", "https://world.huanqiu.com/api/list?node=%22/e3pmh22ph/e3pmh2398%22&offset=0&limit=20",
            "https://world.huanqiu.com/article/"),
           ("china", "国内", "https://china.huanqiu.com/", "https://china.huanqiu.com/article/"),
           ("society", "社会", "https://society.huanqiu.com/", "https://society.huanqiu.com/article/"),
           notes="《环球时报》网站，国际部分多为新华社、央视稿件；立场鲜明，只作二手来源。"),
    _index("sina_technology", "新浪科技", "sina_roll",
           ("roll", "滚动", "https://feed.mix.sina.com.cn/api/roll/get?pageid=372&lid=2431&num=30&page=1", "https://finance.sina.com.cn/"),
           topic="technology", notes="国内科技公司动态最快的一家；带首段。企业宣传较多，由初筛分级。"),
    # --- business and technology ------------------------------------------------
    _outlet("cnbc", "CNBC", ("top", "Top news", "https://www.cnbc.com/id/100003114/device/rss/rss.html"),
            ("economy", "Economy", "https://www.cnbc.com/id/20910258/device/rss/rss.html"), region="US", topic="markets"),
    _index("wallstreetcn", "华尔街见闻", "wscn_flash",
           ("flash", "重要快讯", "https://api-one-wscn.awtmt.com/apiv1/content/lives?channel=global-channel&limit=100", "https://wallstreetcn.com/livenews/"),
           topic="markets", notes="7×24 小时财经快讯，只取编辑标为重要的（约每天 40 条）；同一分钟公布的多项数据合成一条。"),
    _authority("hong_kong_exchanges", "香港交易所",
               ("news", "新闻稿", "https://www.hkex.com.hk/Services/RSS-Feeds/News-Releases?sc_lang=zh-HK"), region="CN", topic="markets", full_text=False),
    _authority("hong_kong_sfc", "香港证监会", ("press", "新闻稿", "https://www.sfc.hk/TC/RSS-Feeds/Press-releases"),
               hosts=("apps.sfc.hk",), region="CN", topic="markets", full_text=False),
    _outlet("techmeme", "Techmeme", ("top", "Top technology", "https://www.techmeme.com/feed.xml"), region="US", topic="technology",
            notes="编辑精选的当日科技头条，单条即代表业界普遍关注。"),
    _outlet("techcrunch", "TechCrunch", ("all", "All", "https://techcrunch.com/feed/"), region="US", topic="technology"),
    _outlet("ars_technica", "Ars Technica", ("all", "All", "https://feeds.arstechnica.com/arstechnica/index"),
            hosts=("arstechnica.com",), region="US", topic="technology", max_age_days=7),
    _outlet("the_verge", "The Verge", ("all", "All", "https://www.theverge.com/rss/index.xml"), region="US", topic="technology", max_age_days=7),
    _outlet("solidot", "Solidot 奇客", ("all", "科技", "https://www.solidot.org/index.rss"), region="GLOBAL", topic="technology", max_age_days=7,
            notes="中文编辑精选的科技与科学要闻，每天十条左右。"),
    _outlet("bleeping_computer", "BleepingComputer", ("all", "Security", "https://www.bleepingcomputer.com/feed/"), region="US",
            topic="technology", max_age_days=7, notes="漏洞、勒索与重大数据泄露。"),
    # --- monetary and financial authorities ----------------------------------------
    _notices("china_pboc", "中国人民银行", "https://www.pbc.gov.cn/goutongjiaoliu/113456/113469/index.html",
             "https://www.pbc.gov.cn/goutongjiaoliu/113456/113469/", topic="economy", notes="货币政策、流动性与金融监管；网址带精确到秒的发布时间。"),
    _notices("china_safe", "国家外汇管理局", "https://www.safe.gov.cn/safe/whxw/index.html", "https://www.safe.gov.cn/safe/", topic="economy"),
    _notices("china_mofcom", "中国商务部", "https://www.mofcom.gov.cn/xwfb/index.html", "https://www.mofcom.gov.cn/xwfb/",
             topic="economy", notes="贸易摩擦、出口管制与新闻发言人谈话。"),
    _notices("china_miit", "工业和信息化部", "https://www.miit.gov.cn/xwfb/index.html", "https://www.miit.gov.cn/xwfb/", topic="technology"),
    _notices("us_treasury", "U.S. Department of the Treasury", "https://home.treasury.gov/news/press-releases",
             "https://home.treasury.gov/news/press-releases/", region="US", topic="economy", notes="制裁、国债与金融监管公告，带精确时间。"),
    _notices("us_state_department", "U.S. Department of State", "https://www.state.gov/press-releases/",
             "https://www.state.gov/releases/", region="US", topic="diplomacy"),
    _authority("hong_kong_monetary_authority", "香港金融管理局",
               ("press", "Press releases", "https://www.hkma.gov.hk/eng/other-information/rss/rss_press-release.xml"),
               hosts=("www.info.gov.hk",), region="CN", topic="economy"),
    _authority("bank_of_canada", "Bank of Canada", ("press", "Press releases", "https://www.bankofcanada.ca/feed/?content_type=press-releases"),
               region="NORTH_AMERICA", topic="economy"),
    _authority("reserve_bank_of_australia", "Reserve Bank of Australia",
               ("media", "Media releases", "https://www.rba.gov.au/rss/rss-cb-media-releases.xml"), region="AUSTRALIA_OCEANIA", topic="economy"),
    _authority("swiss_national_bank", "Swiss National Bank", ("news", "News", "https://www.snb.ch/public/en/rss/news"), region="EUROPE", topic="economy"),
    _authority("us_bea", "U.S. Bureau of Economic Analysis", ("releases", "Releases", "https://apps.bea.gov/rss/rss.xml"),
               hosts=("www.bea.gov",), region="US", topic="economy", notes="美国 GDP、个人消费支出物价等数据。"),
    # --- governments and hazards -------------------------------------------------
    _authority("white_house", "The White House",
               ("presidential_actions", "Presidential actions", "https://www.whitehouse.gov/presidential-actions/feed/"), region="US",
               notes="行政令、公告与备忘录原文。"),
    _authority("us_trade_representative", "U.S. Trade Representative", ("press", "Press", "https://ustr.gov/rss.xml"), region="US", topic="economy"),
    _authority("eu_council", "Council of the European Union",
               ("press", "Press releases", "https://www.consilium.europa.eu/en/rss/pressreleases.ashx"), region="EUROPE"),
    _authority("uk_ministries", "UK Government",
               ("downing_street", "Prime Minister's Office", "https://www.gov.uk/government/organisations/prime-ministers-office-10-downing-street.atom"),
               ("treasury", "HM Treasury", "https://www.gov.uk/government/organisations/hm-treasury.atom"),
               region="EUROPE", notes="只取首相府与财政部，代替每天两百多条的全政府公告流。"),
    _authority("gdacs", "Global Disaster Alert and Coordination System", ("alerts", "Orange and red alerts", "https://www.gdacs.org/xml/rss.xml"),
               topic="disaster", max_age_days=7, full_text=False,
               notes="联合国与欧盟的灾害影响评级；只保留橙色与红色警报，绿色的小地震不入库。"),
)
