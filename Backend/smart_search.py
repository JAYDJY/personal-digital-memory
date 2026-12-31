"""Smart search and evidence-based resolution module using only the Python standard library."""

from __future__ import annotations

import json
import math
import os
import re
import urllib.error
import urllib.request
from dataclasses import dataclass
from datetime import tzinfo
from typing import Any, Callable, Iterable, Sequence

from project_timeline import (
    ProjectInfo,
    NormalizedTimestamp,
    aggregate_projects,
    build_timeline,
    build_timeline_entry,
    canonical_project_key,
    compact_project_key,
    extract_path_components,
    extract_project_info,
    extract_row_timestamp,
    normalize_timestamp,
    project_keys_match,
    sort_timeline_entries,
)

# 可选第三方加速库自动探测（缺失时静默降级至纯 Python 标准库实现）
try:
    from pypinyin import Style as _PYPINYIN_STYLE  # type: ignore[import-not-found]
    from pypinyin import lazy_pinyin as _PYPINYIN_LAZY  # type: ignore[import-not-found]

    HAS_PYPINYIN = True
except ImportError:
    _PYPINYIN_STYLE = None
    _PYPINYIN_LAZY = None
    HAS_PYPINYIN = False

try:
    from rapidfuzz.distance import DamerauLevenshtein as _RF_DAMERAU  # type: ignore[import-not-found]

    HAS_RAPIDFUZZ = True
except ImportError:
    _RF_DAMERAU = None
    HAS_RAPIDFUZZ = False

# Source keyword groups: canonical key -> aliases matched in query and row["source"]
SOURCE_ALIASES: dict[str, tuple[str, ...]] = {
    "antigravity": ("反重力", "antigravity", "agy"),
    "codex": ("codex",),
    "dsh": ("dsh", "deepseek harness"),
    "claude_code": ("claude code", "claudecode", "claude"),
    "wechat": ("微信", "wechat", "wx"),
    "documents": ("普通文档", "本地文档", "文档资料", "documents"),
    "kimi": ("kimi", "moonshot"),
    "qwen": ("通义千问", "千问", "qwen", "qianwen"),
    "chatgpt": ("chatgpt", "openai"),
    "deepseek_export": ("deepseek",),
    "doubao": ("豆包", "doubao"),
    "cursor": ("cursor", "windsurf"),
    "other_ai": ("其他ai", "other_ai"),
}

# Bilingual / synonym groups (all lowercase)
SYNONYM_GROUPS: tuple[tuple[str, ...], ...] = (
    ("土豆兄弟", "brotato"),
    ("杀戮尖塔", "slay the spire"),
    ("个人数字记忆", "personal digital memory", "personaldigitalmemory", "pdm"),
    ("游戏ai迭代", "game ai iteration"),
)

# ---------------------------------------------------------------------------
# M3 纯 Python 轻量拼音、同音/编辑距离模糊匹配与可选本地向量候选适配器
# ---------------------------------------------------------------------------

# 通用现代汉语高频字音节反查表（仅作 pypinyin 缺失时的离线降级实现，不针对任何特定题目硬编码）
_BUILTIN_PINYIN_BY_SYLLABLE: dict[str, str] = {
    "a": "阿啊呵",
    "ai": "爱艾哀埃挨癌矮碍",
    "an": "安按案暗岸氨胺俺",
    "ang": "昂",
    "ao": "奥澳傲熬凹袄",
    "ba": "八把吧巴拔霸罢爸坝芭",
    "bai": "白百败摆拜柏伯",
    "ban": "版办半班板搬伴般颁拌瓣",
    "bang": "帮榜棒绑邦傍",
    "bao": "报保包宝暴抱爆薄饱胞剥",
    "bei": "北被备背倍杯碑悲贝辈卑",
    "ben": "本奔苯笨",
    "beng": "崩泵蹦",
    "bi": "比必笔闭避币壁毕彼鼻逼碧蔽",
    "bian": "变编边便遍辩辨扁鞭",
    "biao": "表标飙镖",
    "bie": "别憋瘪",
    "bin": "宾滨频彬",
    "bing": "并病兵冰饼柄秉",
    "bo": "波播博拨伯玻搏薄泊勃脖",
    "bu": "不部步补布捕堡簿哺",
    "ca": "擦",
    "cai": "才采材财菜彩猜裁踩",
    "can": "参残惨餐灿蚕",
    "cang": "藏仓苍舱",
    "cao": "草操曹槽糙",
    "ce": "测策册侧厕",
    "ceng": "层曾蹭",
    "cha": "查差茶插察叉刹岔",
    "chai": "拆柴差",
    "chan": "产禅缠阐产铲颤",
    "chang": "长常场厂唱畅偿肠尝昌",
    "chao": "超朝潮炒抄吵巢钞",
    "che": "车彻撤扯澈",
    "chen": "陈沉称晨尘臣趁衬",
    "cheng": "成城程称承诚乘呈惩撑橙",
    "chi": "持吃池尺迟齿赤斥驰翅",
    "chong": "重充冲虫崇宠",
    "chou": "抽筹仇臭愁酬稠",
    "chu": "出初处除触楚储厨础畜雏",
    "chuan": "传穿船串川喘",
    "chuang": "创窗床闯疮",
    "chui": "吹垂锤炊",
    "chun": "春纯唇醇蠢",
    "chuo": "戳",
    "ci": "次此词辞刺磁瓷慈赐雌",
    "cong": "从聪葱匆丛",
    "cou": "凑",
    "cu": "促粗醋簇",
    "cuan": "窜篡",
    "cui": "催脆翠摧粹",
    "cun": "存村寸",
    "cuo": "错措挫搓撮",
    "da": "大打达答搭哒",
    "dai": "代带待戴贷袋呆歹殆",
    "dan": "单但淡蛋担弹旦胆诞丹氮",
    "dang": "当党档挡荡",
    "dao": "到道导倒岛刀盗稻悼捣",
    "de": "的得德",
    "deng": "等登灯邓凳澄",
    "di": "地第低底敌弟抵帝递滴迪堤蒂缔",
    "dian": "点电店典垫颠殿淀碘",
    "diao": "调掉吊雕钓",
    "die": "跌叠迭碟蝶爹谍",
    "ding": "定顶订丁盯钉鼎锭",
    "diu": "丢",
    "dong": "动东懂冬董洞冻栋",
    "dou": "都斗豆逗抖陡",
    "du": "度读独毒督堵赌杜肚渡镀",
    "duan": "段断短端锻",
    "dui": "对队堆兑",
    "dun": "顿盾吨蹲炖钝",
    "duo": "多度夺朵躲舵堕",
    "e": "额恶俄饿鹅遏厄扼",
    "en": "恩嗯",
    "er": "而二尔耳儿饵",
    "fa": "发法罚乏阀伐",
    "fan": "反范翻犯繁凡返烦饭泛番贩帆",
    "fang": "方放防房访仿妨芳纺",
    "fei": "非费飞废肥肺菲匪沸",
    "fen": "分份纷粉奋愤氛粪芬",
    "feng": "风封丰峰锋逢缝凤奉疯蜂",
    "fo": "佛",
    "fou": "否",
    "fu": "服复副负富附府父付福夫妇扶幅浮符辅覆赋肤腹缚",
    "ga": "尬",
    "gai": "改该概盖钙",
    "gan": "感干敢赶甘肝杆柑尴",
    "gang": "刚港钢纲岗缸杠",
    "gao": "高告稿搞膏糕镐",
    "ge": "个各格歌哥革割隔阁葛鸽",
    "gei": "给",
    "gen": "跟根",
    "geng": "更耕梗耿",
    "gong": "工公共攻功供宫贡弓躬巩",
    "gou": "构够购沟狗勾钩苟",
    "gu": "古故固股顾鼓谷骨孤估雇姑辜",
    "gua": "挂瓜刮寡",
    "guai": "怪乖拐",
    "guan": "关管观官馆惯冠贯灌罐",
    "guang": "光广逛",
    "gui": "规贵归鬼轨桂柜跪龟",
    "gun": "滚棍",
    "guo": "国过果郭锅裹",
    "ha": "哈",
    "hai": "还海害孩亥骇",
    "han": "汉含寒汗喊罕旱焊憾涵",
    "hang": "行航杭巷",
    "hao": "好号毫豪耗浩皓",
    "he": "和合何核河喝贺盒赫荷禾",
    "hei": "黑嘿",
    "hen": "很狠恨痕",
    "heng": "横恒衡哼",
    "hong": "红宏洪轰虹鸿烘",
    "hou": "后候厚猴喉吼",
    "hu": "户护互呼湖胡虎糊忽狐壶弧",
    "hua": "化话花画划华滑哗",
    "huai": "坏怀淮徊",
    "huan": "换环还缓欢患唤幻焕",
    "huang": "黄荒慌皇晃谎煌",
    "hui": "会回挥汇灰毁慧辉恢绘惠贿",
    "hun": "混婚魂昏浑",
    "huo": "活或火获货伙惑霍祸",
    "ji": "机及基记计技集际极级即既己纪给济季寄急击激积绩鸡奇辑剂肌籍迹寂",
    "jia": "家加价假架驾甲佳嘉嫁夹",
    "jian": "建间见件简检减尖剑健坚渐监兼荐舰践剪肩键鉴艰煎",
    "jiang": "将讲降江奖疆姜浆僵",
    "jiao": "教交较叫角脚校焦胶骄娇浇搅",
    "jie": "结解接界节街借介阶届姐戒杰揭捷洁劫竭",
    "jin": "进金今近仅紧尽禁津锦筋晋浸巾",
    "jing": "经精京境景警静竞净镜敬径井晶惊颈",
    "jiong": "窘",
    "jiu": "就究九旧救酒久纠舅",
    "ju": "局具据举居句巨聚剧距拒俱惧矩拘菊",
    "juan": "卷捐圈倦",
    "jue": "决觉绝掘角爵",
    "jun": "军均君菌俊峻",
    "ka": "卡咖喀",
    "kai": "开凯慨楷",
    "kan": "看刊砍堪勘坎",
    "kang": "抗康慷扛",
    "kao": "考靠烤拷",
    "ke": "可科克客课刻颗壳渴咳棵苛",
    "ken": "肯垦恳啃",
    "keng": "坑",
    "kong": "空控恐孔",
    "kou": "口扣寇",
    "ku": "库苦酷哭裤枯窟",
    "kua": "跨夸垮",
    "kuai": "快块会筷",
    "kuan": "宽款",
    "kuang": "况框矿狂旷筐",
    "kui": "亏愧溃窥馈",
    "kun": "困昆捆",
    "kuo": "扩括阔廓",
    "la": "拉啦辣腊垃",
    "lai": "来赖莱",
    "lan": "兰蓝览栏拦懒烂篮缆",
    "lang": "浪郎朗狼廊",
    "lao": "老劳牢捞佬姥",
    "le": "了乐勒",
    "lei": "类雷累泪垒肋",
    "leng": "冷愣棱",
    "li": "理力立里利历离例丽李礼励粒黎厘隶厉俐",
    "lian": "联连练链脸恋怜廉炼帘",
    "liang": "两量亮良粮凉梁辆谅",
    "liao": "料疗聊辽了廖",
    "lie": "列烈裂猎劣",
    "lin": "林临邻淋磷鳞",
    "ling": "领令灵零另龄凌铃岭",
    "liu": "流留六刘柳硫",
    "long": "龙隆笼垄拢",
    "lou": "楼漏露陋",
    "lu": "路录陆鲁露炉鹿录戮芦卢",
    "lv": "律率绿旅虑滤履驴",
    "luan": "乱卵",
    "lue": "略掠",
    "lun": "论轮伦沦",
    "luo": "落罗逻洛络裸螺",
    "ma": "马码妈麻骂嘛吗玛",
    "mai": "买麦卖脉迈埋",
    "man": "满慢漫曼瞒蛮",
    "mang": "忙盲茫芒",
    "mao": "毛贸矛冒貌猫帽茂",
    "me": "么",
    "mei": "美每没媒妹眉梅煤枚魅酶",
    "men": "们门闷",
    "meng": "梦猛盟蒙萌",
    "mi": "密米秘迷弥谜蜜觅",
    "mian": "面免棉眠绵勉缅",
    "miao": "秒描苗妙庙瞄",
    "mie": "灭蔑",
    "min": "民敏敏悯皿",
    "ming": "明名命鸣铭冥",
    "miu": "谬",
    "mo": "模末莫默魔磨膜摸墨陌脉抹",
    "mou": "某谋",
    "mu": "目木母幕牧墓慕募亩",
    "na": "那拿纳哪娜钠呐",
    "nai": "耐奶奈乃",
    "nan": "南难男",
    "nang": "囊",
    "nao": "脑闹恼",
    "ne": "呢",
    "nei": "内",
    "nen": "嫩",
    "neng": "能",
    "ni": "你拟逆尼泥匿妮",
    "nian": "年念粘碾",
    "niang": "娘酿",
    "niao": "鸟尿",
    "nie": "捏",
    "nin": "您",
    "ning": "宁凝拧",
    "niu": "牛扭纽",
    "nong": "农浓弄",
    "nu": "努怒奴",
    "nv": "女",
    "nuan": "暖",
    "nue": "虐",
    "nuo": "诺挪",
    "o": "哦",
    "ou": "欧偶呕",
    "pa": "怕爬帕扒",
    "pai": "排派拍牌徘",
    "pan": "判盘盼攀叛畔",
    "pang": "旁胖庞",
    "pao": "跑炮泡抛袍",
    "pei": "配培陪赔佩胚",
    "pen": "喷盆",
    "peng": "朋碰彭膨棚捧",
    "pi": "批皮疲辟匹啤脾屁譬",
    "pian": "片篇偏骗便",
    "piao": "票漂飘",
    "pie": "撇",
    "pin": "品拼频贫聘",
    "ping": "平评屏凭瓶苹萍坪",
    "po": "破迫坡颇婆泼魄",
    "pou": "剖",
    "pu": "普铺扑谱葡朴瀑",
    "qi": "其起期气企器七奇齐弃启妻骑旗棋欺漆戚泣凄",
    "qia": "恰洽卡",
    "qian": "前千签钱潜浅迁欠牵铅谦歉",
    "qiang": "强抢墙枪腔",
    "qiao": "桥巧敲悄乔侨翘",
    "qie": "切且窃茄",
    "qin": "亲侵勤琴禽寝芹",
    "qing": "情请清轻青庆倾晴氢卿",
    "qiong": "穷琼",
    "qiu": "求球秋丘囚",
    "qu": "区去取曲趣趋驱渠屈躯",
    "quan": "全权圈泉劝拳券",
    "que": "确缺却雀",
    "qun": "群裙",
    "ran": "然燃染",
    "rang": "让壤嚷",
    "rao": "绕扰饶",
    "re": "热惹",
    "ren": "人任认仁忍刃韧",
    "reng": "仍扔",
    "ri": "日",
    "rong": "容融荣绒熔",
    "rou": "肉柔揉",
    "ru": "如入乳儒辱蠕",
    "ruan": "软",
    "rui": "锐瑞",
    "run": "润",
    "ruo": "若弱",
    "sa": "撒洒萨",
    "sai": "赛塞",
    "san": "三散伞",
    "sang": "丧桑",
    "sao": "扫骚嫂",
    "se": "色涩瑟",
    "sen": "森",
    "seng": "僧",
    "sha": "杀沙啥傻刹砂",
    "shai": "晒筛",
    "shan": "山善闪删衫扇擅陕",
    "shang": "上商伤赏尚",
    "shao": "少烧稍哨绍",
    "she": "设社涉射摄舍蛇舌奢",
    "shen": "深身神申审甚伸慎肾",
    "sheng": "生声省升胜剩圣盛绳",
    "shi": "是时实事市使十世式识视师试史室示始石施适食失势士诗释驶湿饰拾矢",
    "shou": "手收受首守售授瘦寿兽",
    "shu": "数书术属树输述熟署束舒疏叔蔬鼠暑",
    "shua": "刷耍",
    "shuai": "衰率帅摔",
    "shuan": "栓",
    "shuang": "双爽霜",
    "shui": "水谁税睡",
    "shun": "顺瞬",
    "shuo": "说硕烁",
    "si": "思司四死私丝似斯寺撕伺",
    "song": "送松宋颂耸",
    "sou": "搜艘",
    "su": "素速诉苏宿俗塑肃宿",
    "suan": "算酸蒜",
    "sui": "随岁碎虽遂髓",
    "sun": "损孙笋",
    "suo": "所索缩锁",
    "ta": "他她它塔踏塌",
    "tai": "台态太抬泰胎",
    "tan": "谈探弹坦炭碳叹摊贪",
    "tang": "堂糖汤躺唐烫塘",
    "tao": "套讨逃陶涛桃掏",
    "te": "特",
    "teng": "腾疼藤",
    "ti": "体提题替梯踢剔",
    "tian": "天田填甜添",
    "tiao": "条调挑跳",
    "tie": "铁贴帖",
    "ting": "听停庭厅挺艇",
    "tong": "同通统痛童铜筒",
    "tou": "头投透偷",
    "tu": "图土突途涂徒兔吐",
    "tuan": "团",
    "tui": "推退腿颓",
    "tun": "吞屯",
    "tuo": "托脱拖妥拓",
    "wa": "挖瓦娃哇袜",
    "wai": "外歪",
    "wan": "完万晚玩湾弯碗顽挽",
    "wang": "网王望往亡忘旺汪",
    "wei": "为位未维委威微围危伟尾味卫唯谓伪慰",
    "wen": "文问稳温闻纹吻蚊",
    "weng": "翁",
    "wo": "我握卧窝沃",
    "wu": "无物五务武误午舞屋污乌雾悟伍勿",
    "xi": "系西席习细喜戏洗吸稀息夕惜袭悉溪膝锡",
    "xia": "下夏吓狭峡辖虾瞎",
    "xian": "现先线限显险县献鲜贤闲咸弦仙",
    "xiang": "想向象像项相乡香响享箱详降",
    "xiao": "小效校消笑销晓肖削萧",
    "xie": "些写协解斜鞋谢泄械携谐",
    "xin": "新心信薪辛欣芯",
    "xing": "行性形星兴型醒幸姓刑",
    "xiong": "兄雄胸凶熊",
    "xiu": "修休秀袖绣锈嗅",
    "xu": "需许续序须虚徐蓄绪叙",
    "xuan": "选宣悬旋玄",
    "xue": "学雪血削穴",
    "xun": "训迅寻询巡循旬",
    "ya": "亚压呀雅牙押鸭芽",
    "yan": "研严言演验眼延沿颜盐烟燕掩厌咽炎",
    "yang": "样养阳洋央扬氧羊痒",
    "yao": "要药邀遥摇腰咬耀",
    "ye": "也业夜叶页野液爷",
    "yi": "一以已意义议易移医依益艺异亿遗疑宜仪译亦抑椅乙疫",
    "yin": "因引音银印饮隐阴姻吟",
    "ying": "应影营英硬迎盈映鹰婴",
    "yo": "哟",
    "yong": "用永拥勇涌泳庸",
    "you": "有由又游优友右油邮犹诱幼幽",
    "yu": "与于育余语预遇域宇羽玉雨鱼欲愈娱裕渔御狱",
    "yuan": "元原员院远源愿园圆援缘冤",
    "yue": "月约越阅跃乐岳",
    "yun": "运云允韵孕晕",
    "za": "杂砸",
    "zai": "在再载灾栽仔",
    "zan": "赞暂咱",
    "zang": "脏葬藏",
    "zao": "造早遭噪燥糟",
    "ze": "则责择泽",
    "zei": "贼",
    "zen": "怎",
    "zeng": "增曾赠",
    "zha": "炸扎闸渣眨",
    "zhai": "债摘窄宅",
    "zhan": "展战占站斩沾盏",
    "zhang": "长张章涨掌账障丈",
    "zhao": "找照招召兆赵着罩",
    "zhe": "这者着折哲遮",
    "zhen": "真阵镇针震珍诊振",
    "zheng": "正政证争整征症挣郑",
    "zhi": "之只知制直指至治质志职值执支织止纸智致置址脂枝汁滞殖",
    "zhong": "中重种众终钟忠肿",
    "zhou": "周州洲轴舟昼皱",
    "zhu": "主住注助著驻柱筑猪珠祝煮",
    "zhua": "抓",
    "zhuai": "拽",
    "zhuan": "转专传赚砖撰",
    "zhuang": "装状壮撞庄桩",
    "zhui": "追坠缀",
    "zhun": "准",
    "zhuo": "桌捉卓拙",
    "zi": "资自子字紫仔姿滋",
    "zong": "总宗综纵棕踪",
    "zou": "走奏",
    "zu": "组足族阻祖租卒",
    "zuan": "钻",
    "zui": "最罪嘴醉",
    "zun": "尊遵",
    "zuo": "作做座坐左昨佐",
}

_BUILTIN_CHAR_TO_PINYIN: dict[str, str] = {}
for _syl, _chars in _BUILTIN_PINYIN_BY_SYLLABLE.items():
    for _ch in _chars:
        if _ch not in _BUILTIN_CHAR_TO_PINYIN:
            _BUILTIN_CHAR_TO_PINYIN[_ch] = _syl

# GB2312 一级常用汉字（3755字，编码范围 0xB0A1..0xD7F9）按汉语拼音字典序排列的 23 个首字母分界码
_GB2312_L1_INITIALS: tuple[tuple[int, str], ...] = (
    (0xB0A1, "a"),
    (0xB0C5, "b"),
    (0xB2C1, "c"),
    (0xB4EE, "d"),
    (0xB6EA, "e"),
    (0xB7A2, "f"),
    (0xB8C1, "g"),
    (0xB9FE, "h"),
    (0xBBF7, "j"),
    (0xBFA6, "k"),
    (0xC0AC, "l"),
    (0xC2E8, "m"),
    (0xC4C3, "n"),
    (0xC5B6, "o"),
    (0xC5BE, "p"),
    (0xC6DA, "q"),
    (0xC8BB, "r"),
    (0xC8F6, "s"),
    (0xCBFA, "t"),
    (0xCDDA, "w"),
    (0xCEF4, "x"),
    (0xD1B9, "y"),
    (0xD4D1, "z"),
)


def _gb2312_level1_initial(ch: str) -> str | None:
    """利用 Python 内置 gb2312 编解码器提取 3755 个一级常用汉字的拼音首字母。"""
    try:
        raw = ch.encode("gb2312")
    except UnicodeEncodeError:
        return None
    if len(raw) != 2:
        return None
    code = (raw[0] << 8) | raw[1]
    if code < 0xB0A1 or code > 0xD7F9:
        return None
    for bound, letter in reversed(_GB2312_L1_INITIALS):
        if code >= bound:
            return letter
    return None


def _char_to_initial(ch: str) -> str:
    syl = _char_to_pinyin(ch)
    if syl and syl[0].isascii():
        return syl[0]
    fb = _gb2312_level1_initial(ch)
    return fb if fb else ""


def _is_cjk_char(ch: str) -> bool:
    return "\u4e00" <= ch <= "\u9fff"


def _char_to_pinyin(ch: str) -> str | None:
    if not _is_cjk_char(ch):
        return None
    if HAS_PYPINYIN and _PYPINYIN_LAZY is not None and _PYPINYIN_STYLE is not None:
        res = _PYPINYIN_LAZY(ch, style=_PYPINYIN_STYLE.NORMAL, errors="ignore")
        if res and res[0]:
            cleaned = re.sub(r"[^a-z]", "", res[0].lower().replace("ü", "v"))
            if cleaned:
                return cleaned
    return _BUILTIN_CHAR_TO_PINYIN.get(ch)


def text_to_pinyin_syllables(text: str) -> list[str]:
    """将文本中的连续汉字序列转为无声调拼音音节列表（未知汉字以原字符占位）。"""
    if not text:
        return []
    if HAS_PYPINYIN and _PYPINYIN_LAZY is not None and _PYPINYIN_STYLE is not None:
        raw_list = _PYPINYIN_LAZY(text, style=_PYPINYIN_STYLE.NORMAL)
        out: list[str] = []
        for item in raw_list:
            cleaned = re.sub(r"[^a-z]", "", item.lower().replace("ü", "v"))
            if cleaned:
                out.append(cleaned)
        return out
    syllables: list[str] = []
    for ch in text:
        if _is_cjk_char(ch):
            syl = _BUILTIN_CHAR_TO_PINYIN.get(ch)
            syllables.append(syl if syl else ch)
    return syllables


def _fuzzy_phonetic_key(syl: str) -> str:
    """将常见平翘舌与前后鼻音归一，用于中文同音/近音错字容错。"""
    s = syl.lower()
    if s.startswith("zh"):
        s = "z" + s[2:]
    elif s.startswith("ch"):
        s = "c" + s[2:]
    elif s.startswith("sh"):
        s = "s" + s[2:]
    elif s.startswith("l") and len(s) > 1:
        s = "n" + s[1:]
    if s.endswith("ang"):
        s = s[:-1]
    elif s.endswith("eng"):
        s = s[:-1]
    elif s.endswith("ing"):
        s = s[:-1]
    return s


def damerau_levenshtein(a: str, b: str, max_dist: int = 3) -> int:
    """计算 Damerau-Levenshtein 编辑距离（支持相邻字符换位，缺失 rapidfuzz 时纯 Python 实现）。"""
    if a == b:
        return 0
    la, lb = len(a), len(b)
    if abs(la - lb) > max_dist:
        return max_dist + 1
    if HAS_RAPIDFUZZ and _RF_DAMERAU is not None:
        dist = int(_RF_DAMERAU.distance(a, b, score_cutoff=max_dist))
        return dist if dist <= max_dist else max_dist + 1

    if la == 0:
        return lb
    if lb == 0:
        return la

    prev2: list[int] | None = None
    prev1 = list(range(lb + 1))
    for i in range(1, la + 1):
        curr = [i] + [0] * lb
        ai = a[i - 1]
        row_min = i
        for j in range(1, lb + 1):
            cost = 0 if ai == b[j - 1] else 1
            val = min(
                prev1[j] + 1,
                curr[j - 1] + 1,
                prev1[j - 1] + cost,
            )
            if (
                i > 1
                and j > 1
                and prev2 is not None
                and ai == b[j - 2]
                and a[i - 2] == b[j - 1]
            ):
                val = min(val, prev2[j - 2] + 1)
            curr[j] = val
            if val < row_min:
                row_min = val
        if row_min > max_dist:
            return max_dist + 1
        prev2 = prev1
        prev1 = curr
    return prev1[lb]


def _syllable_edit_distance(seq_a: Sequence[str], seq_b: Sequence[str], max_dist: int = 2) -> int:
    """计算音节序列编辑距离（支持相邻换位）。"""
    la, lb = len(seq_a), len(seq_b)
    if abs(la - lb) > max_dist:
        return max_dist + 1
    prev2: list[int] | None = None
    prev1 = list(range(lb + 1))
    for i in range(1, la + 1):
        curr = [i] + [0] * lb
        ai = seq_a[i - 1]
        row_min = i
        for j in range(1, lb + 1):
            cost = 0 if ai == seq_b[j - 1] else 1
            val = min(prev1[j] + 1, curr[j - 1] + 1, prev1[j - 1] + cost)
            if (
                i > 1
                and j > 1
                and prev2 is not None
                and ai == seq_b[j - 2]
                and seq_a[i - 2] == seq_b[j - 1]
            ):
                val = min(val, prev2[j - 2] + 1)
            curr[j] = val
            if val < row_min:
                row_min = val
        if row_min > max_dist:
            return max_dist + 1
        prev2 = prev1
        prev1 = curr
    return prev1[lb]


_CJK_RUN_RE = re.compile(r"[\u4e00-\u9fff]+")
_ASCII_WORD_RE = re.compile(r"[a-z0-9]+")


def _score_pinyin_and_fuzzy(
    text_norm: str,
    primary_kw: str,
    synonym_variants: Sequence[str],
    *,
    is_short_metadata: bool = False,
) -> tuple[float, str]:
    """Tier-2 混合模糊评分：全拼、拼音首字母、中文同音/错字容错、英文拼写容错。"""
    if not text_norm or not primary_kw:
        return 0.0, "none"

    candidates_kw = [primary_kw, *synonym_variants]
    best_score = 0.0
    best_type = "none"

    cjk_runs = _CJK_RUN_RE.findall(text_norm)
    ascii_words = _ASCII_WORD_RE.findall(text_norm)

    # 预计算目标文本的汉字片段拼音音节与首字母
    run_meta: list[tuple[str, list[str], list[str], str]] = []
    for run in cjk_runs:
        syls = text_to_pinyin_syllables(run)
        fuzzy_syls = [_fuzzy_phonetic_key(s) for s in syls]
        initials = "".join(_char_to_initial(ch) for ch in run)
        run_meta.append((run, syls, fuzzy_syls, initials))

    for kw in candidates_kw:
        kw_clean = kw.replace(" ", "")
        if not kw_clean:
            continue

        # 路径 A：纯 ASCII 字母查询（可能是全拼、拼音首字母或英文拼写错误）
        if re.fullmatch(r"[a-z]+", kw_clean):
            # A1. 全拼匹配（音节边界严格对齐，防止跨音节误撞）
            if len(kw_clean) >= 4 and run_meta:
                for run, syls, _, _ in run_meta:
                    n = len(syls)
                    for i in range(n):
                        acc = ""
                        for j in range(i, min(n, i + 12)):
                            s = syls[j]
                            if not s.isascii():
                                break
                            acc += s
                            span = j - i + 1
                            if span >= 2 and acc == kw_clean:
                                ratio = span / max(n, 1)
                                sc = 66.0 + ratio * 6.0
                                if sc > best_score:
                                    best_score, best_type = sc, "pinyin_full"
                            elif (
                                span >= 3
                                and len(kw_clean) >= 7
                                and abs(len(acc) - len(kw_clean)) <= 1
                                and damerau_levenshtein(acc, kw_clean, max_dist=1) == 1
                            ):
                                ratio = span / max(n, 1)
                                sc = 56.0 + ratio * 4.0
                                if sc > best_score:
                                    best_score, best_type = sc, "pinyin_full_fuzzy"
                            if len(acc) > len(kw_clean) + 1:
                                break

            # A2. 拼音首字母匹配（>=3 字母允许子串；2 字母仅允许精确等于整个元数据字段首字母）
            if len(kw_clean) >= 2 and run_meta:
                for run, syls, _, initials in run_meta:
                    if not initials:
                        continue
                    if len(kw_clean) == 2:
                        if is_short_metadata and initials == kw_clean and len(run) == 2:
                            sc = 58.0
                            if sc > best_score:
                                best_score, best_type = sc, "pinyin_initials_exact"
                    else:
                        if initials == kw_clean:
                            sc = 64.0
                            if sc > best_score:
                                best_score, best_type = sc, "pinyin_initials_exact"
                        elif kw_clean in initials:
                            ratio = len(kw_clean) / max(len(initials), 1)
                            sc = 57.0 + ratio * 5.0
                            if sc > best_score:
                                best_score, best_type = sc, "pinyin_initials"

            # A3. 英文拼写错字容错（编辑距离）
            if len(kw_clean) >= 4 and ascii_words:
                max_d = 1 if len(kw_clean) < 7 else 2
                # 单英文词与相邻双词合并均纳入检查
                en_targets = list(ascii_words)
                for idx_w in range(len(ascii_words) - 1):
                    en_targets.append(ascii_words[idx_w] + ascii_words[idx_w + 1])
                for word in en_targets:
                    if len(word) < 4:
                        continue
                    dist = damerau_levenshtein(kw_clean, word, max_dist=max_d)
                    if dist <= max_d:
                        sim = 1.0 - dist / max(len(kw_clean), len(word))
                        if sim >= 0.75:
                            sc = 55.0 + sim * 8.0
                            if sc > best_score:
                                best_score, best_type = sc, "en_typo_fuzzy"

        # 路径 B：含汉字查询（同音错字 / 近音错字 / 字符编辑距离容错）
        kw_cjk_runs = _CJK_RUN_RE.findall(kw)
        if kw_cjk_runs and run_meta:
            q_han = "".join(kw_cjk_runs)
            q_len = len(q_han)
            if q_len >= 2:
                q_syls = text_to_pinyin_syllables(q_han)
                q_fuzzy = [_fuzzy_phonetic_key(s) for s in q_syls]
                q_all_ascii_syls = all(s.isascii() for s in q_syls)

                for run, syls, fuzzy_syls, _ in run_meta:
                    r_len = len(run)
                    if r_len < max(2, q_len - 1):
                        continue

                    # B1. 等长滑窗同音/近音/音节编辑距离检查
                    if r_len >= q_len:
                        for i in range(0, r_len - q_len + 1):
                            win = run[i : i + q_len]
                            win_syls = syls[i : i + q_len]
                            win_fuzzy = fuzzy_syls[i : i + q_len]
                            shared_chars = sum(1 for a_c, b_c in zip(q_han, win) if a_c == b_c)

                            # 完全同音（如 土豆兄地->土豆兄弟、杀戮剑塔->杀戮尖塔、写做->写作）
                            if q_all_ascii_syls and win_syls == q_syls and win != q_han:
                                if q_len >= 3 or shared_chars >= 1:
                                    sc = 65.0 + min(5.0, (q_len / max(r_len, 1)) * 5.0)
                                    if sc > best_score:
                                        best_score, best_type = sc, "phonetic_exact"
                                    continue

                            # 近音完全一致（如平翘舌/前后鼻音，要求长度>=3且至少1字相同）
                            if (
                                q_all_ascii_syls
                                and q_len >= 3
                                and win_fuzzy == q_fuzzy
                                and shared_chars >= 1
                            ):
                                sc = 60.0 + min(4.0, (q_len / max(r_len, 1)) * 4.0)
                                if sc > best_score:
                                    best_score, best_type = sc, "phonetic_fuzzy"
                                continue

                            # 长度>=4 中文错字：音节编辑距离<=1（自然覆盖 徒手兄弟->土豆兄弟）
                            if q_all_ascii_syls and q_len >= 4:
                                s_dist = _syllable_edit_distance(q_syls, win_syls, max_dist=1)
                                if s_dist == 1 and shared_chars >= 2:
                                    sc = 57.0 + min(4.0, (q_len / max(r_len, 1)) * 4.0)
                                    if sc > best_score:
                                        best_score, best_type = sc, "phonetic_typo"
                                    continue
                                fs_dist = _syllable_edit_distance(q_fuzzy, win_fuzzy, max_dist=1)
                                if fs_dist == 1 and shared_chars >= 2:
                                    sc = 54.0 + min(4.0, (q_len / max(r_len, 1)) * 4.0)
                                    if sc > best_score:
                                        best_score, best_type = sc, "phonetic_fuzzy_typo"
                                    continue

                    # B2. 字符级 Damerau-Levenshtein 容错（长度>=4 允许删/插/换/相邻倒置 1 字）
                    if q_len >= 4:
                        for win_len in (q_len, q_len - 1, q_len + 1):
                            if win_len < 3 or win_len > r_len:
                                continue
                            for i in range(0, r_len - win_len + 1):
                                win = run[i : i + win_len]
                                dist = damerau_levenshtein(q_han, win, max_dist=1)
                                if dist == 1:
                                    sc = 58.0 + min(4.0, (win_len / max(r_len, 1)) * 4.0)
                                    if sc > best_score:
                                        best_score, best_type = sc, "zh_typo_fuzzy"

    return best_score, best_type


def _cosine_similarity(vec_a: Sequence[float], vec_b: Sequence[float]) -> float:
    if not vec_a or not vec_b or len(vec_a) != len(vec_b):
        return 0.0
    dot = sum(x * y for x, y in zip(vec_a, vec_b))
    na = math.sqrt(sum(x * x for x in vec_a))
    nb = math.sqrt(sum(y * y for y in vec_b))
    if na <= 0.0 or nb <= 0.0:
        return 0.0
    return dot / (na * nb)


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[override]
        raise urllib.error.HTTPError(req.full_url, code, "redirect_blocked", headers, fp)


def _is_loopback_http_url(url: str) -> bool:
    from urllib.parse import urlparse

    parsed = urlparse((url or "").strip())
    if parsed.scheme not in ("http", "https"):
        return False
    host = (parsed.hostname or "").strip().lower()
    return host in ("127.0.0.1", "localhost", "::1")


def _safe_local_opener() -> urllib.request.OpenerDirector:
    return urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirectHandler())


class OllamaEmbeddingProvider:
    """可选本机 Ollama Embedding 适配器（默认 qwen3-embedding:0.6b，离线/未启动时静默降级）。

    安全红线：
    - 仅允许连接本机回环地址（127.0.0.1 / localhost / ::1），禁用代理与 HTTP 重定向。
    - 默认传入 keep_alive=0，向量计算完成即刻卸载模型释放内存。
    """

    def __init__(
        self,
        model: str = "qwen3-embedding:0.6b",
        base_url: str = "http://127.0.0.1:11434",
        timeout: float = 1.2,
        keep_alive: int | str = 0,
    ) -> None:
        self.model = model
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.keep_alive = keep_alive
        self._available_cache: bool | None = None

    def is_available(self, *, force_refresh: bool = False) -> bool:
        if os.environ.get("PDM_DISABLE_OLLAMA", "").strip().lower() in ("1", "true", "yes"):
            return False
        if not _is_loopback_http_url(self.base_url):
            self._available_cache = False
            return False
        if self._available_cache is not None and not force_refresh:
            return self._available_cache
        try:
            opener = _safe_local_opener()
            req = urllib.request.Request(f"{self.base_url}/api/tags", method="GET")
            with opener.open(req, timeout=min(self.timeout, 0.35)) as resp:
                if resp.status != 200:
                    self._available_cache = False
                    return False
                data = json.loads(resp.read().decode("utf-8", errors="replace"))
                models = data.get("models") if isinstance(data, dict) else None
                if isinstance(models, list):
                    names = {
                        str(m.get("name", "")).strip().lower()
                        for m in models
                        if isinstance(m, dict)
                    }
                    target = self.model.lower()
                    self._available_cache = any(
                        n == target or n.startswith(target.split(":")[0]) for n in names
                    )
                else:
                    self._available_cache = False
        except Exception:
            self._available_cache = False
        return bool(self._available_cache)

    def embed_texts(self, texts: Sequence[str]) -> list[list[float]] | None:
        if not texts or not self.is_available():
            return None
        try:
            opener = _safe_local_opener()
            body = json.dumps(
                {
                    "model": self.model,
                    "input": list(texts),
                    "keep_alive": self.keep_alive,
                }
            ).encode("utf-8")
            req = urllib.request.Request(
                f"{self.base_url}/api/embed",
                data=body,
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with opener.open(req, timeout=self.timeout) as resp:
                data = json.loads(resp.read().decode("utf-8", errors="replace"))
            embeddings = data.get("embeddings") if isinstance(data, dict) else None
            if isinstance(embeddings, list) and len(embeddings) == len(texts):
                return [[float(v) for v in vec] for vec in embeddings]
        except Exception:
            self._available_cache = False
            return None
        return None


def detect_capabilities(*, probe_ollama: bool = False) -> dict[str, Any]:
    """探测当前运行环境的智能检索增强能力（无外部依赖时完整离线可用）。"""
    ollama_available = False
    if probe_ollama:
        ollama_available = OllamaEmbeddingProvider().is_available(force_refresh=True)
    return {
        "offline_core": True,
        "pinyin_backend": "pypinyin" if HAS_PYPINYIN else "builtin_stdlib",
        "fuzzy_backend": "rapidfuzz" if HAS_RAPIDFUZZ else "builtin_stdlib",
        "vector_backend": "ollama:qwen3-embedding:0.6b" if ollama_available else "disabled_or_offline",
        "has_pypinyin": HAS_PYPINYIN,
        "has_rapidfuzz": HAS_RAPIDFUZZ,
        "ollama_embedding_available": ollama_available,
    }

# Generic record/item carrier nouns used in conversational framing
_GENERIC_CARRIER_NOUNS: tuple[str, ...] = (
    "记录",
    "条目",
    "内容",
    "数据",
    "信息",
    "任务",
    "事件",
    "文档",
    "笔记",
    "文件",
    "消息",
    "日志",
    "对话",
    "原文",
    "全文",
    "正文",
    "数据库",
    "库里",
    "项",
)

_CARRIER_ALT = "|".join(sorted(_GENERIC_CARRIER_NOUNS, key=len, reverse=True))

# Generic interrogative target nouns only stripped when preceded by a demonstrative/interrogative
_ZH_GENERIC_TARGET_RE = re.compile(
    r"^(?:那个|这个|哪个|什么|啥|哪些)\s*(?:游戏|项目|主题|东西|内容|记录|条目|笔记|事件|文档)"
)
_ZH_GENERIC_TARGET_SUFFIX_RE = re.compile(
    r"(?:那个|这个|哪个|什么|啥|哪些)\s*(?:游戏|项目|主题|东西|内容|记录|条目|笔记|事件|文档)$"
)
_EN_GENERIC_TARGET_PREFIX_RE = re.compile(
    r"^(?:which|what)\s+(?:game|project|topic|thing|one|entry|entries|record|records|note|notes|item|items|log|logs)\b"
)

# Conversational Chinese prefixes/suffixes stripped iteratively from query edges
_PREFIX_PATTERNS: tuple[str, ...] = tuple(
    sorted(
        {
            "请问",
            "麻烦帮我",
            "麻烦",
            "帮我",
            "帮忙",
            "给我",
            "发我",
            "让我",
            "我想",
            "我要",
            "想",
            "要",
            "能不能",
            "能否",
            "可以",
            "可否",
            "能把",
            "请把",
            "请",
            "把",
            "之前",
            "以前",
            "上次",
            "刚才",
            "原来",
            "原本",
            "库里",
            "数据库里",
            "数据库",
            "下面",
            "里面",
            "里边",
            "里",
            "中",
            "找一下",
            "查一下",
            "搜一下",
            "翻一下",
            "调一下",
            "看一下",
            "看一眼",
            "搜一搜",
            "找找看",
            "找找",
            "查查",
            "翻翻",
            "看看",
            "看下",
            "查下",
            "找下",
            "搜下",
            "有没有",
            "有无",
            "都有哪些",
            "都有",
            "检索一下",
            "检索",
            "搜索一下",
            "搜索",
            "查找一下",
            "查找",
            "查询一下",
            "查询",
            "找出",
            "查出",
            "搜出",
            "调出",
            "列出",
            "查看",
            "浏览",
            "展示",
            "显示",
            "看",
            "找",
            "查",
            "搜",
            "翻",
            "调",
            "记过",
            "记的",
            "记了",
            "记录过",
            "记录的",
            "记录了",
            "记录",
            "存过",
            "存的",
            "存了",
            "写着",
            "写的是",
            "写了",
            "写的",
            "提到过",
            "提到了",
            "提到",
            "提及",
            "涉及",
            "关于",
            "有关",
            "也就是",
            "就是",
            "那个",
            "这个",
            "那条",
            "这条",
            "哪条",
            "哪一条",
            "哪个",
            "哪一个",
            "哪份",
            "哪项",
            "哪些",
            "一下",
            "的",
        },
        key=len,
        reverse=True,
    )
)

_SUFFIX_PATTERNS: tuple[str, ...] = tuple(
    sorted(
        {
            "谢谢",
            "感谢",
            "相关记录",
            "相关内容",
            "相关数据",
            "相关任务",
            "相关条目",
            "相关事件",
            "相关的",
            "相关",
            "有关的",
            "有关",
            "的记录",
            "的条目",
            "的数据",
            "的任务",
            "的内容",
            "的信息",
            "的事件",
            "的文档",
            "的笔记",
            "的文件",
            "的消息",
            "的日志",
            "的原文",
            "的项",
            "原文给我",
            "发我看看",
            "给我看看",
            "能调出来",
            "调出来",
            "能发下",
            "发我一下",
            "发我",
            "发下",
            "给我",
            "来看看",
            "看看",
            "看下",
            "写的是什么",
            "写的是啥",
            "写了什么",
            "写了啥",
            "写的啥",
            "写的",
            "叫什么",
            "叫啥",
            "是什么内容",
            "是什么",
            "是啥",
            "在哪里",
            "在哪",
            "有哪些",
            "还在",
            "来着",
            "也就是",
            "就是",
            "那条",
            "这条",
            "那个",
            "这个",
            "哪条",
            "哪些",
            "里边",
            "里面",
            "里",
            "中",
            "一下",
            "呗",
            "吧",
            "呢",
            "吗",
            "不",
            "呀",
            "啊",
            "哦",
            "嘛",
            "哈",
            "啦",
            "的",
        },
        key=len,
        reverse=True,
    )
)

# Leading interrogative framing such as "哪份记录是关于 ..." / "哪条记录提到了 ..."
_LEADING_INTERROGATIVE_RE = re.compile(
    rf"^(?:哪(?:一)?(?:个|条|份|项|篇|段|些)?|什么|哪些)\s*(?:{_CARRIER_ALT})?\s*"
    rf"(?:(?:是|有|属于|包含|含有|提到过|提到了|提到|提及|涉及|写着|写的是|写了|讲的是|讲了|讲|记着|记的是|记了)\s*)?"
    rf"(?:(?:关于|有关)\s*)?"
)

# English conversational framing words stripped only from query edges so interior
# title words (e.g. "the" in "Slay the Spire") remain intact.
_EN_EDGE_WORDS: frozenset[str] = frozenset(
    {
        "a",
        "about",
        "an",
        "and",
        "any",
        "anything",
        "are",
        "as",
        "at",
        "be",
        "been",
        "by",
        "can",
        "check",
        "contain",
        "contained",
        "contains",
        "content",
        "could",
        "database",
        "db",
        "detail",
        "details",
        "did",
        "do",
        "doc",
        "docs",
        "document",
        "documents",
        "does",
        "entries",
        "entry",
        "event",
        "events",
        "fetch",
        "file",
        "files",
        "find",
        "for",
        "from",
        "get",
        "give",
        "had",
        "has",
        "have",
        "how",
        "i",
        "in",
        "info",
        "information",
        "into",
        "is",
        "it",
        "item",
        "items",
        "its",
        "keep",
        "kept",
        "list",
        "log",
        "logged",
        "logs",
        "look",
        "may",
        "me",
        "mention",
        "mentioned",
        "mentions",
        "message",
        "messages",
        "might",
        "my",
        "note",
        "noted",
        "notes",
        "of",
        "on",
        "open",
        "or",
        "original",
        "our",
        "please",
        "pull",
        "quote",
        "read",
        "record",
        "recorded",
        "records",
        "said",
        "save",
        "saved",
        "saves",
        "say",
        "says",
        "search",
        "see",
        "should",
        "show",
        "some",
        "store",
        "stored",
        "stores",
        "tell",
        "text",
        "that",
        "the",
        "there",
        "these",
        "this",
        "those",
        "to",
        "up",
        "us",
        "verbatim",
        "view",
        "was",
        "we",
        "were",
        "what",
        "when",
        "where",
        "which",
        "who",
        "will",
        "with",
        "would",
        "write",
        "writes",
        "written",
        "wrote",
        "you",
    }
)

_EN_CONTRACTIONS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\bwhat['’]s\b", re.IGNORECASE), "what is"),
    (re.compile(r"\bwhere['’]s\b", re.IGNORECASE), "where is"),
    (re.compile(r"\bthere['’]s\b", re.IGNORECASE), "there is"),
    (re.compile(r"\bit['’]s\b", re.IGNORECASE), "it is"),
    (re.compile(r"\bcan['’]t\b", re.IGNORECASE), "cannot"),
    (re.compile(r"\bdon['’]t\b", re.IGNORECASE), "do not"),
    (re.compile(r"\bdoesn['’]t\b", re.IGNORECASE), "does not"),
    (re.compile(r"\bdidn['’]t\b", re.IGNORECASE), "did not"),
    (re.compile(r"\bhaven['’]t\b", re.IGNORECASE), "have not"),
    (re.compile(r"\bhasn['’]t\b", re.IGNORECASE), "has not"),
    (re.compile(r"\b([a-z0-9]+)['’]s\b", re.IGNORECASE), r"\1"),
)

# Explicit ID/number filter patterns (must carry an explicit identifier cue;
# bare numbers like "2025" are intentionally left untouched as qualifiers).
_ID_PATTERNS: tuple[re.Pattern[str], ...] = (
    # Qualified "<source>:<id>" form (LHS must contain at least one letter to avoid timestamps)
    re.compile(
        r"(?<![a-z0-9_])([a-z][a-z0-9_-]*:[a-z0-9_-]+)(?![a-z0-9_])",
        re.IGNORECASE,
    ),
    # English carrier + numeric ID: "entry #1", "record 1", "record id 1", "item no. 2"
    re.compile(
        r"(?<![a-z0-9])(?:entry|record|item|note|log|doc|document|message|event)\s+"
        r"(?:(?:id|no\.?|number)\s*(?:=|:)?\s*|#\s*)?([0-9]+)(?![a-z0-9])",
        re.IGNORECASE,
    ),
    re.compile(
        r"(?:编号|序号|(?<![a-z0-9])id(?![a-z0-9])|(?<![a-z0-9])no\.?(?![a-z0-9])|(?<![a-z0-9])number(?![a-z0-9]))"
        r"\s*(?:为|是|=|:|：)?\s*#?\s*([a-z0-9][a-z0-9_:-]*)(?:\s*号)?(?:\s*的)?",
        re.IGNORECASE,
    ),
    re.compile(
        r"第\s*([0-9]+)\s*(?:号|条|项|份|个|篇|段)(?:\s*的)?",
        re.IGNORECASE,
    ),
    re.compile(
        r"(?<!\S)#\s*([a-z0-9][a-z0-9_:-]*)(?:\s*的)?",
        re.IGNORECASE,
    ),
    re.compile(
        r"(?<![a-z0-9])([0-9]+)\s*号(?:\s*的)?",
        re.IGNORECASE,
    ),
)

_PUNCT_RE = re.compile(r"[？?！!。.,，、：:；;\"'“”‘’（）()【】\[\]{}<>《》/\\|_~`]+")
_SOFT_PUNCT_RE = re.compile(r"[？?！!。.,，、；;\"'“”‘’（）()【】\[\]{}<>《》/\\|~`]+")
_SPACE_RE = re.compile(r"\s+")
_HYPHEN_RE = re.compile(r"[-_]+")

# 时间意图短语（按长度降序匹配，优先于口语去噪提取）
_LATEST_INTENT_PHRASES: tuple[str, ...] = tuple(
    sorted(
        {
            "最新一条",
            "最近一条",
            "最近一次",
            "上一次",
            "最后一次",
            "最后一条",
            "最新的",
            "最近的",
            "上次的",
            "最后的",
            "最新",
            "最近",
            "上次",
            "最后",
            "刚刚",
            "most recent",
            "latest",
            "newest",
            "recent",
            "last",
        },
        key=len,
        reverse=True,
    )
)

_EARLIEST_INTENT_PHRASES: tuple[str, ...] = tuple(
    sorted(
        {
            "最早一条",
            "最早一次",
            "第一次",
            "第一条",
            "最早的",
            "最初的",
            "首次",
            "最早",
            "最初",
            "earliest",
            "oldest",
            "first",
        },
        key=len,
        reverse=True,
    )
)

_TIMELINE_INTENT_PHRASES: tuple[str, ...] = tuple(
    sorted(
        {
            "时间线",
            "时间轴",
            "历史记录",
            "历史进展",
            "按时间排序",
            "按时间",
            "都做了什么",
            "都干了什么",
            "都做了啥",
            "都干了啥",
            "做了什么",
            "干了什么",
            "做了啥",
            "干了啥",
            "改了什么",
            "改了啥",
            "进展",
            "历史",
            "chronology",
            "timeline",
            "history",
        },
        key=len,
        reverse=True,
    )
)

_ASC_ORDER_PHRASES: tuple[str, ...] = (
    "从早到晚",
    "按正序",
    "正序",
    "升序",
    "chronological",
    "ascending",
    "asc",
)

_DESC_ORDER_PHRASES: tuple[str, ...] = (
    "从晚到早",
    "按倒序",
    "倒序",
    "降序",
    "descending",
    "desc",
)


@dataclass(frozen=True)
class _MatchRecord:
    score: float
    index: int
    row: dict[str, Any]
    matched_field: str
    match_type: str
    project_info: ProjectInfo
    timestamp_info: NormalizedTimestamp | None


def _expand_english_contractions(text: str) -> str:
    s = text
    for pat, repl in _EN_CONTRACTIONS:
        s = pat.sub(repl, s)
    return s


def _normalize_text(text: Any) -> str:
    """Lowercase, expand common English contractions, normalize punctuation/hyphens, collapse spaces."""
    if not isinstance(text, str):
        return ""
    s = _expand_english_contractions(text.lower())
    s = _HYPHEN_RE.sub(" ", s)
    s = _PUNCT_RE.sub(" ", s)
    s = _SPACE_RE.sub(" ", s).strip()
    return s


def _build_source_groups(rows: Sequence[dict[str, Any]]) -> list[tuple[str, ...]]:
    """Combine static SOURCE_ALIASES with dynamic source names observed in rows."""
    groups: list[tuple[str, ...]] = list(SOURCE_ALIASES.values())
    known_aliases: set[str] = {alias for grp in groups for alias in grp}
    seen_raw: set[str] = set()

    for row in rows:
        if not isinstance(row, dict):
            continue
        raw_src = row.get("source")
        if not isinstance(raw_src, str) or not raw_src or raw_src in seen_raw:
            continue
        seen_raw.add(raw_src)
        src_norm = _normalize_text(raw_src)
        if src_norm and src_norm not in known_aliases:
            groups.append((src_norm,))
            known_aliases.add(src_norm)
    return groups


def _build_source_groups_from_names(source_names: Sequence[str] | None) -> list[tuple[str, ...]]:
    """Build source alias groups from a deduplicated list of known source names."""
    groups: list[tuple[str, ...]] = list(SOURCE_ALIASES.values())
    known_aliases: set[str] = {alias for grp in groups for alias in grp}
    if not source_names:
        return groups
    for raw_src in source_names:
        if not isinstance(raw_src, str) or not raw_src:
            continue
        src_norm = _normalize_text(raw_src)
        if src_norm and src_norm not in known_aliases:
            groups.append((src_norm,))
            known_aliases.add(src_norm)
    return groups


def _alias_pattern(alias: str) -> str:
    escaped = re.escape(alias)
    if re.fullmatch(r"[a-z0-9 ]+", alias):
        return rf"(?<![a-z0-9]){escaped}(?![a-z0-9])"
    return escaped


_ZH_VERSION_NUMS: dict[str, str] = {
    "一": "1",
    "二": "2",
    "两": "2",
    "三": "3",
    "四": "4",
    "五": "5",
    "六": "6",
    "七": "7",
    "八": "8",
    "九": "9",
    "十": "10",
}

_VERSION_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"第\s*([0-9]+)\s*版(?:本)?", re.IGNORECASE),
    re.compile(r"第\s*([一二两三四五六七八九十])\s*版(?:本)?"),
    re.compile(r"(?<![a-z0-9])v(?:er(?:sion)?)?\.?\s*([0-9]+(?:\.[0-9]+)*)(?![a-z0-9])", re.IGNORECASE),
)

_EXPLICIT_VERSION_IN_TEXT_RE = re.compile(
    r"第\s*([0-9]+|[一二两三四五六七八九十])\s*版(?:本)?"
    r"|(?<![a-z0-9])v(?:er(?:sion)?)?\.?\s*([0-9]+(?:\.[0-9]+)*)(?![a-z0-9.])",
    re.IGNORECASE,
)


def _normalize_version_token(raw: str) -> str:
    cleaned = raw.strip().lower()
    if cleaned in _ZH_VERSION_NUMS:
        return _ZH_VERSION_NUMS[cleaned]
    if cleaned.startswith("v") and len(cleaned) > 1 and cleaned[1].isdigit():
        cleaned = cleaned[1:]
    return cleaned


def _extract_version_constraints(raw_query: str) -> list[str]:
    """提取查询中显式的版本号约束（如“第738版”“第二版”“v2.1”），防止错引其他版本。"""
    found: list[str] = []
    text = raw_query or ""
    for pat in _VERSION_PATTERNS:
        for m in pat.finditer(text):
            ver = _normalize_version_token(m.group(1))
            if ver and ver not in found:
                found.append(ver)
    return found


def _strip_version_phrases(text: str) -> str:
    """在已通过版本号硬锁过滤的候选上，辅助剥离查询中的版本修饰词以便匹配文件名/摘要。"""
    out = text
    for pat in _VERSION_PATTERNS:
        out = pat.sub(" ", out)
    return _SPACE_RE.sub(" ", out).strip()


def _row_matches_versions(row: dict[str, Any], version_constraints: Sequence[str]) -> bool:
    """P1-5 版本号防错引锁：若查询包含显式版本号，候选必须严格匹配该版本号，绝不错引其他版本。"""
    if not version_constraints:
        return True

    # 1. 若记录带有结构化版本号字段（如 file_versions 融合记录），严格比对结构化版本号
    for vkey in ("version_no", "version_number", "version"):
        vval = row.get(vkey)
        if vval is not None and str(vval).strip():
            row_ver = _normalize_version_token(str(vval))
            return all(ver == row_ver for ver in version_constraints)

    haystack = " ".join(
        str(row.get(k) or "")
        for k in ("name", "title", "text", "source_file", "path")
    ).lower()
    if not haystack.strip():
        return False

    # 2. 若文本中已显式声明版本号（如“第261版”或“v2”），必须与显式版本号集合精确匹配，
    #    禁止被正文中的普通数字（如日期/价格/序号）误放行
    explicit_in_row = {
        _normalize_version_token(m.group(1) or m.group(2))
        for m in _EXPLICIT_VERSION_IN_TEXT_RE.finditer(haystack)
        if (m.group(1) or m.group(2))
    }
    if explicit_in_row:
        return all(ver in explicit_in_row for ver in version_constraints)

    # 3. 兜底：无显式版本标记的普通记录，检查数字边界匹配
    for ver in version_constraints:
        esc = re.escape(ver)
        matched = bool(
            re.search(rf"第\s*{esc}\s*版", haystack)
            or re.search(rf"(?<![a-z0-9])v(?:er(?:sion)?)?\.?\s*{esc}(?![a-z0-9.])", haystack)
            or re.search(rf"(?<![0-9]){esc}(?![0-9])", haystack)
        )
        if not matched:
            return False
    return True


def _extract_id_filters(raw_query: str) -> tuple[list[str], str]:
    """Extract explicit ID/number constraints before punctuation normalization."""
    text = _expand_english_contractions(raw_query.lower())
    text = _SOFT_PUNCT_RE.sub(" ", text)
    text = _SPACE_RE.sub(" ", text).strip()
    found_ids: list[str] = []

    for pat in _ID_PATTERNS:
        while True:
            match = pat.search(text)
            if not match:
                break
            token = match.group(1).strip().lower()
            if token and token not in found_ids:
                found_ids.append(token)
            text = (text[: match.start()] + " " + text[match.end() :]).strip()
            text = _SPACE_RE.sub(" ", text)

    return found_ids, text


def _extract_sources(
    norm_query: str,
    candidate_groups: Sequence[tuple[str, ...]] | None = None,
) -> tuple[list[tuple[str, ...]], str]:
    """Extract source filters and surrounding source-locative phrasing from query."""
    groups = list(candidate_groups) if candidate_groups is not None else list(SOURCE_ALIASES.values())
    matched_groups: list[tuple[str, ...]] = []
    remaining = norm_query

    # Strip source phrase with optional preposition ("在/从/来自/出自/把") and
    # optional source-locative suffix ("那边/来源/里/中/的").
    for aliases in groups:
        sorted_aliases = sorted(aliases, key=len, reverse=True)
        group_matched = False
        for alias in sorted_aliases:
            alias_re = _alias_pattern(alias)
            phrase_re = re.compile(
                rf"(?:(?:从|在|来自|出自|把)\s*)?{alias_re}"
                rf"(?:\s*(?:(?:数据)?(?:来源|源|平台|库|端|渠道|工具)|那边|那里|这边|这里))?"
                rf"(?:\s*(?:里边|里面|里|中|内|上(?!次|一次|回|周|月|年|午)))?"
                rf"(?:\s*的)?"
            )
            if phrase_re.search(remaining):
                group_matched = True
                remaining = phrase_re.sub(" ", remaining)
                remaining = _SPACE_RE.sub(" ", remaining).strip()
        if group_matched:
            matched_groups.append(aliases)

    remaining = _SPACE_RE.sub(" ", remaining).strip()
    return matched_groups, remaining


def _is_protected_term(text: str) -> bool:
    for group in SYNONYM_GROUPS:
        if text in group:
            return True
    return False


def _strip_english_edge_words(text: str) -> str:
    """Strip leading/trailing English conversational framing words without touching interior tokens."""
    if not text or _is_protected_term(text):
        return text

    s = text
    m = _EN_GENERIC_TARGET_PREFIX_RE.match(s)
    if m and not _is_protected_term(s):
        s = s[m.end() :].strip()

    tokens = s.split()
    while tokens and tokens[0] in _EN_EDGE_WORDS:
        joined = " ".join(tokens)
        if _is_protected_term(joined):
            break
        tokens.pop(0)
        # Re-check "which game" / "what project" after peeling leading words
        joined_after = " ".join(tokens)
        m2 = _EN_GENERIC_TARGET_PREFIX_RE.match(joined_after)
        if m2 and not _is_protected_term(joined_after):
            tokens = joined_after[m2.end() :].strip().split()

    while tokens and tokens[-1] in _EN_EDGE_WORDS:
        joined = " ".join(tokens)
        if _is_protected_term(joined):
            break
        tokens.pop()

    return " ".join(tokens)


def _strip_trailing_carrier(text: str) -> str:
    """Strip a generic trailing carrier noun (e.g. '记录', '条目') when attached to content."""
    s = text
    changed = True
    while changed and s:
        changed = False
        for noun in sorted(_GENERIC_CARRIER_NOUNS, key=len, reverse=True):
            if _is_protected_term(s):
                continue
            if s == noun:
                return ""
            if s.endswith(" " + noun):
                s = s[: -(len(noun) + 1)].strip()
                changed = True
                break
            elif s.endswith(noun) and len(s) > len(noun):
                candidate = s[: -len(noun)].strip()
                if candidate and (
                    candidate[-1].isascii()
                    or _is_protected_term(candidate)
                    or candidate.endswith("的")
                    or len(noun) >= 2
                ):
                    s = candidate
                    changed = True
                    break
    return s


def _strip_conversational_noise(text: str) -> str:
    """Iteratively remove conversational Chinese/English framing while preserving unknown qualifiers."""
    s = _SPACE_RE.sub(" ", text).strip()

    changed = True
    while changed and s:
        changed = False

        if _is_protected_term(s):
            break

        # 1. Leading Chinese interrogative framing (e.g., "哪条记录提到了 ...")
        m = _LEADING_INTERROGATIVE_RE.match(s)
        if m and m.end() > 0:
            candidate = s[m.end() :].strip()
            if candidate != s:
                s = candidate
                changed = True
                continue

        # 2. Leading generic target slot (e.g. "那个游戏")
        m_zh_pre = _ZH_GENERIC_TARGET_RE.match(s)
        if m_zh_pre and m_zh_pre.end() > 0:
            candidate = s[m_zh_pre.end() :].strip()
            if candidate != s:
                s = candidate
                changed = True
                continue

        # 3. English edge framing words
        en_stripped = _strip_english_edge_words(s)
        if en_stripped != s:
            s = en_stripped
            changed = True
            continue

        # 4. Chinese edge prefixes
        for prefix in _PREFIX_PATTERNS:
            if s.startswith(prefix) and not _is_protected_term(s):
                candidate = s[len(prefix) :].strip()
                if candidate != s:
                    s = candidate
                    changed = True
                    break
        if changed:
            continue

        # 5. Chinese edge suffixes
        for suffix in _SUFFIX_PATTERNS:
            if s.endswith(suffix) and not _is_protected_term(s):
                candidate = s[: -len(suffix)].strip()
                if candidate != s:
                    s = candidate
                    changed = True
                    break
        if changed:
            continue

        # 6. Trailing generic target slot (after longer suffix phrases like "是什么内容")
        m_zh_suf = _ZH_GENERIC_TARGET_SUFFIX_RE.search(s)
        if m_zh_suf and m_zh_suf.start() < len(s):
            candidate = s[: m_zh_suf.start()].strip()
            if candidate != s:
                s = candidate
                changed = True
                continue

        # 7. Trailing generic carrier nouns
        stripped_carrier = _strip_trailing_carrier(s)
        if stripped_carrier != s:
            s = stripped_carrier
            changed = True

    # Remove standalone "的" left between words
    s = re.sub(r"(?:^|\s)的(?:\s|$)", " ", s)
    return _SPACE_RE.sub(" ", s).strip()


def _expand_synonyms(kw: str) -> tuple[str, list[str]]:
    """Return (primary_kw, synonym_variants) without duplicating primary_kw."""
    variants: list[str] = []
    seen: set[str] = {kw}

    for group in SYNONYM_GROUPS:
        for src in group:
            if src in kw:
                for dst in group:
                    if dst == src:
                        continue
                    replaced = _SPACE_RE.sub(" ", kw.replace(src, dst)).strip()
                    if replaced and replaced not in seen:
                        seen.add(replaced)
                        variants.append(replaced)

    return kw, variants


def _tokenize_with_synonyms(kw: str) -> list[tuple[str, ...]]:
    """Split query into semantic units, preserving multi-word synonyms."""
    remaining = kw
    units: list[tuple[str, ...]] = []

    for group in SYNONYM_GROUPS:
        for alias in sorted(group, key=len, reverse=True):
            if alias in remaining:
                units.append(group)
                remaining = remaining.replace(alias, " ")
                break

    for tok in _SPACE_RE.sub(" ", remaining).strip().split():
        if tok and tok != "的":
            units.append((tok,))

    return units


def _matches_source(row_source: str, source_groups: Sequence[tuple[str, ...]]) -> bool:
    if not source_groups:
        return True
    src_norm = _normalize_text(row_source)
    return any(
        any(alias in src_norm for alias in group)
        for group in source_groups
    )


def _row_candidate_ids(row: dict[str, Any]) -> set[str]:
    """Return normalized ID strings associated with a row (full id and raw local id)."""
    candidates: set[str] = set()
    row_id = row.get("id")
    if row_id is not None:
        id_str = str(row_id).strip().lower()
        if id_str:
            candidates.add(id_str)
            # If id is prefixed with "<source>:", also expose the local suffix.
            raw_source = row.get("source")
            if isinstance(raw_source, str) and raw_source.strip():
                prefix = raw_source.strip().lower() + ":"
                if id_str.startswith(prefix) and len(id_str) > len(prefix):
                    candidates.add(id_str[len(prefix) :])
            elif ":" in id_str:
                _, tail = id_str.split(":", 1)
                if tail:
                    candidates.add(tail)

    raw_id = row.get("raw_id")
    if raw_id is not None:
        raw_str = str(raw_id).strip().lower()
        if raw_str:
            candidates.add(raw_str)

    return candidates


def _matches_ids(row: dict[str, Any], id_filters: Sequence[str]) -> bool:
    if not id_filters:
        return True
    candidates = _row_candidate_ids(row)
    return all(fid in candidates for fid in id_filters)


def _score_text_with_type(
    text_norm: str,
    primary_kw: str,
    synonym_variants: Sequence[str],
    token_units: Sequence[tuple[str, ...]],
) -> tuple[float, str]:
    """Compute relevance score and match type for a single normalized text field."""
    if not text_norm:
        return 0.0, "none"

    # Short project aliases must be whole tokens, not e.g. the prefix of pdm81.
    synonym_variants = [v for v in synonym_variants if v != "pdm"
                        or re.search(r"(?<![a-z0-9])pdm(?![a-z0-9])", text_norm)]
    # 1. Exact match
    if text_norm == primary_kw:
        return 100.0, "exact"
    if any(text_norm == v for v in synonym_variants):
        return 95.0, "synonym_exact"

    # 2. Prefix match
    if text_norm.startswith(primary_kw):
        return 85.0 + min(5.0, len(primary_kw) / max(len(text_norm), 1) * 5.0), "prefix"
    for v in synonym_variants:
        if text_norm.startswith(v):
            return 80.0 + min(5.0, len(v) / max(len(text_norm), 1) * 5.0), "synonym_prefix"

    # 3. Full substring match
    if primary_kw in text_norm:
        ratio = len(primary_kw) / max(len(text_norm), 1)
        return 70.0 + ratio * 10.0, "substring"
    for v in synonym_variants:
        if v in text_norm:
            ratio = len(v) / max(len(text_norm), 1)
            return 65.0 + ratio * 10.0, "synonym_substring"

    # 4. Multi-token match (all semantic units present)
    if len(token_units) > 1:
        matched_units = sum(
            1 for unit in token_units if any(alias in text_norm for alias in unit)
        )
        if matched_units == len(token_units):
            return 55.0 + min(8.0, matched_units * 2.0), "multi_token"

    return 0.0, "none"


def _score_text(
    text_norm: str,
    primary_kw: str,
    synonym_variants: Sequence[str],
    token_units: Sequence[tuple[str, ...]],
) -> float:
    """Compute relevance score for a single normalized text field."""
    score, _ = _score_text_with_type(text_norm, primary_kw, synonym_variants, token_units)
    return score


def _extract_time_intent(norm_query: str) -> tuple[str | None, str | None, str]:
    """从规范化查询中提取时间意图与排序方向，返回 (time_intent, explicit_order, remaining)。"""
    remaining = norm_query
    time_intent: str | None = None
    explicit_order: str | None = None

    def _strip_phrases(text: str, phrases: Sequence[str]) -> tuple[bool, str]:
        matched = False
        cur = text
        for phrase in phrases:
            pat = re.compile(_alias_pattern(phrase))
            if pat.search(cur):
                matched = True
                cur = pat.sub(" ", cur)
                cur = _SPACE_RE.sub(" ", cur).strip()
        return matched, cur

    asc_hit, remaining = _strip_phrases(remaining, _ASC_ORDER_PHRASES)
    if asc_hit:
        explicit_order = "asc"

    desc_hit, remaining = _strip_phrases(remaining, _DESC_ORDER_PHRASES)
    if desc_hit and explicit_order is None:
        explicit_order = "desc"

    latest_hit, remaining = _strip_phrases(remaining, _LATEST_INTENT_PHRASES)
    earliest_hit, remaining = _strip_phrases(remaining, _EARLIEST_INTENT_PHRASES)
    timeline_hit, remaining = _strip_phrases(remaining, _TIMELINE_INTENT_PHRASES)

    if earliest_hit and not latest_hit:
        time_intent = "earliest"
    elif latest_hit:
        time_intent = "latest"
    elif timeline_hit or explicit_order is not None:
        time_intent = "timeline"

    return time_intent, explicit_order, remaining


def _row_search_fields(
    row: dict[str, Any],
    proj_info: ProjectInfo,
) -> list[tuple[str, str, float, bool]]:
    """提取单条记录用于混合检索的全部加权字段：(field_name, normalized_text, weight, is_short_metadata)。"""
    fields: list[tuple[str, str, float, bool]] = []

    name_norm = _normalize_text(row.get("name", ""))
    if name_norm:
        fields.append(("name", name_norm, 1.0, False))

    title_val = row.get("title")
    if isinstance(title_val, str) and title_val.strip():
        title_norm = _normalize_text(title_val)
        if title_norm:
            fields.append(("title", title_norm, 0.95, True))

    path_parts = extract_path_components(row)
    parent_dir = path_parts.get("parent_dir")
    if isinstance(parent_dir, str) and parent_dir.strip():
        pdir_norm = _normalize_text(parent_dir)
        if pdir_norm:
            fields.append(("parent_dir", pdir_norm, 0.98, True))

    filename = path_parts.get("filename")
    file_stem = path_parts.get("file_stem")
    file_tokens = [s for s in (file_stem, filename) if isinstance(s, str) and s.strip()]
    if file_tokens:
        file_norm = _normalize_text(" ".join(file_tokens))
        if file_norm:
            fields.append(("filename", file_norm, 0.92, True))

    if proj_info.project_key is not None:
        proj_texts = [
            p
            for p in (
                proj_info.project,
                proj_info.raw_label,
                proj_info.project_key.replace("_", " "),
                compact_project_key(proj_info.project_key),
            )
            if isinstance(p, str) and p
        ]
        if proj_texts:
            proj_norm = _normalize_text(" ".join(proj_texts))
            if proj_norm:
                fields.append(("project", proj_norm, 0.96, True))

    extra_parts: list[str] = []
    for key in ("description", "tags", "aliases", "cwd", "source_file"):
        val = row.get(key)
        if isinstance(val, str) and val.strip():
            extra_parts.append(val)
        elif isinstance(val, (list, tuple)):
            extra_parts.extend(str(item) for item in val)
    if extra_parts:
        extra_norm = _normalize_text(" ".join(extra_parts))
        if extra_norm:
            fields.append(("secondary", extra_norm, 0.55, False))

    return fields


def _vector_fallback_candidates(
    kw: str,
    filtered_rows: Sequence[tuple[int, dict[str, Any], ProjectInfo, NormalizedTimestamp | None]],
    *,
    embed_fn: Callable[[Sequence[str]], list[list[float]] | None] | None = None,
    vector_threshold: float = 0.72,
) -> list[_MatchRecord]:
    """Tier-3 可选本地向量候选召回（仅在词法/拼音/模糊均无命中且向量提供方可用时触发）。"""
    if not kw or not filtered_rows:
        return []
    provider_fn = embed_fn
    if provider_fn is None:
        provider = OllamaEmbeddingProvider()
        if not provider.is_available():
            return []
        provider_fn = provider.embed_texts

    doc_texts: list[str] = []
    for _, row, proj_info, _ in filtered_rows:
        path_parts = extract_path_components(row)
        segments = [
            proj_info.project or "",
            path_parts.get("parent_dir") or "",
            path_parts.get("file_stem") or "",
            str(row.get("title") or ""),
            str(row.get("name") or "")[:400],
        ]
        doc_texts.append(" ".join(s for s in segments if s).strip())

    try:
        vectors = provider_fn([kw, *doc_texts])
    except Exception:
        return []

    if not vectors or len(vectors) != len(doc_texts) + 1:
        return []

    q_vec = vectors[0]
    scored_vec: list[tuple[float, int, dict[str, Any], ProjectInfo, NormalizedTimestamp | None]] = []
    for (idx, row, proj_info, ts_info), d_vec in zip(filtered_rows, vectors[1:]):
        sim = _cosine_similarity(q_vec, d_vec)
        if sim >= vector_threshold:
            scored_vec.append((sim, idx, row, proj_info, ts_info))

    if not scored_vec:
        return []

    max_sim = max(item[0] for item in scored_vec)
    # 仅保留与最高相似度接近（差值<=0.06）的高置信度候选，防止把低相关噪音拉入
    out: list[_MatchRecord] = []
    for sim, idx, row, proj_info, ts_info in scored_vec:
        if sim >= max_sim - 0.06:
            out.append(
                _MatchRecord(
                    score=40.0 + sim * 20.0,
                    index=idx,
                    row=row,
                    matched_field="vector",
                    match_type="vector_semantic",
                    project_info=proj_info,
                    timestamp_info=ts_info,
                )
            )
    return out


def _resolve_explicit_source_groups(
    source: str | None,
    candidate_groups: Sequence[tuple[str, ...]],
) -> list[tuple[str, ...]]:
    """Resolve an explicit source filter argument into matching source alias group(s)."""
    if not isinstance(source, str):
        return []
    cleaned = _normalize_text(source)
    if not cleaned or cleaned in ("all", "any", "*", "全部", "全部来源"):
        return []
    matched: list[tuple[str, ...]] = []
    for grp in candidate_groups:
        if any(cleaned == alias or alias == cleaned for alias in grp):
            matched.append(grp)
    if not matched:
        for grp in candidate_groups:
            if any(cleaned in alias or alias in cleaned for alias in grp):
                matched.append(grp)
    if not matched:
        matched.append((cleaned,))
    return matched


def parse_query_plan(
    query: str,
    *,
    project: str | None = None,
    source: str | None = None,
    known_sources: Sequence[str] | None = None,
    alias_groups: Sequence[tuple[str, ...]] | None = None,
) -> dict[str, Any]:
    """解析查询计划（供 SQLite FTS5/索引预筛选复用，确保与 resolve() 100% 语义同源）。"""
    if not isinstance(query, str):
        query = ""

    target_project_key = (
        canonical_project_key(project, alias_groups=alias_groups)
        if isinstance(project, str) and project.strip()
        else None
    )
    candidate_source_groups = _build_source_groups_from_names(known_sources)
    explicit_source_groups = _resolve_explicit_source_groups(source, candidate_source_groups)

    if not query.strip() and target_project_key is None and not explicit_source_groups:
        return {
            "is_empty": True,
            "id_filters": [],
            "source_groups": [],
            "time_intent": None,
            "query_order": None,
            "kw": "",
            "primary_kw": "",
            "synonym_variants": [],
            "token_units": [],
            "version_constraints": [],
            "vs_primary": "",
            "vs_synonyms": [],
            "vs_tokens": [],
            "target_project_key": None,
            "kw_project_key": None,
        }

    id_filters, query_without_ids = _extract_id_filters(query)
    norm_q = _normalize_text(query_without_ids)

    source_groups, remaining = _extract_sources(norm_q, candidate_source_groups)
    for grp in explicit_source_groups:
        if grp not in source_groups:
            source_groups.append(grp)
    time_intent, query_order, remaining = _extract_time_intent(remaining)
    kw = _strip_conversational_noise(remaining)

    if kw and kw != "项目" and kw.endswith("项目") and len(kw) > 2:
        cand_kw = kw[:-2].strip()
        if cand_kw:
            kw = cand_kw
    elif kw and kw.startswith("项目 ") and len(kw) > 3:
        kw = kw[3:].strip()
    elif kw == "项目" and (target_project_key or source_groups or id_filters):
        kw = ""

    if (id_filters or source_groups or target_project_key) and kw in _GENERIC_CARRIER_NOUNS:
        kw = ""

    is_empty = not kw and not id_filters and not source_groups and target_project_key is None
    primary_kw, synonym_variants = _expand_synonyms(kw) if kw else ("", [])
    token_units = _tokenize_with_synonyms(primary_kw) if kw else []
    kw_project_key = canonical_project_key(kw, alias_groups=alias_groups) if kw else None
    version_constraints = _extract_version_constraints(query)
    version_stripped_kw = _strip_version_phrases(primary_kw) if (version_constraints and primary_kw) else ""
    vs_primary, vs_synonyms = (
        _expand_synonyms(version_stripped_kw)
        if version_stripped_kw and version_stripped_kw != primary_kw
        else ("", [])
    )
    vs_tokens = _tokenize_with_synonyms(vs_primary) if vs_primary else []

    return {
        "is_empty": is_empty,
        "id_filters": id_filters,
        "source_groups": source_groups,
        "time_intent": time_intent,
        "query_order": query_order,
        "kw": kw,
        "primary_kw": primary_kw,
        "synonym_variants": synonym_variants,
        "token_units": token_units,
        "version_constraints": version_constraints,
        "vs_primary": vs_primary,
        "vs_synonyms": vs_synonyms,
        "vs_tokens": vs_tokens,
        "target_project_key": target_project_key,
        "kw_project_key": kw_project_key,
    }


def build_search_index_fields(row: dict[str, Any]) -> tuple[str, str, str, str]:
    """为 SQLite FTS5 trigram 索引构建 (content_norm, pinyin_full, pinyin_init, phonetic_fuzzy)。"""
    proj_info = extract_project_info(row)
    fields = _row_search_fields(row, proj_info)

    content_parts: list[str] = []
    pinyin_full_parts: list[str] = []
    pinyin_init_parts: list[str] = []
    phonetic_fuzzy_parts: list[str] = []

    seen_runs: set[str] = set()
    for fname, ftext, _, _ in fields:
        if ftext:
            content_parts.append(ftext)
        # secondary 含完整绝对路径字符串，不参与拼音/错字模糊以免路径系统词误撞（与 Tier-2 规则保持一致）
        if fname == "secondary" or not ftext:
            continue
        scan_text = ftext[:300] if fname == "name" and len(ftext) > 300 else ftext
        for run in _CJK_RUN_RE.findall(scan_text):
            if run in seen_runs:
                continue
            seen_runs.add(run)
            syls = text_to_pinyin_syllables(run)
            if syls:
                ascii_syls = [s for s in syls if s.isascii()]
                if ascii_syls:
                    pinyin_full_parts.append("".join(ascii_syls))
                    phonetic_fuzzy_parts.append("".join(_fuzzy_phonetic_key(s) for s in ascii_syls))
            inits = "".join(_char_to_initial(ch) for ch in run)
            if inits:
                pinyin_init_parts.append(inits)

    return (
        " ".join(content_parts),
        " ".join(pinyin_full_parts),
        " ".join(pinyin_init_parts),
        " ".join(phonetic_fuzzy_parts),
    )


def _search_detailed(
    query: str,
    rows: Iterable[dict[str, Any]],
    *,
    project: str | None = None,
    source: str | None = None,
    order: str | None = None,
    alias_groups: Sequence[tuple[str, ...]] | None = None,
    target_tz: tzinfo | None = None,
    enable_vector: bool = False,
    embed_fn: Callable[[Sequence[str]], list[list[float]] | None] | None = None,
    vector_threshold: float = 0.72,
) -> tuple[list[_MatchRecord], str | None, str | None]:
    """Return (detailed_records, time_intent, effective_order)."""
    if not isinstance(query, str):
        query = ""

    row_list = [row for row in rows if isinstance(row, dict) and "id" in row]
    if not row_list:
        return [], None, None

    target_project_key = (
        canonical_project_key(project, alias_groups=alias_groups)
        if isinstance(project, str) and project.strip()
        else None
    )
    candidate_source_groups = _build_source_groups(row_list)
    explicit_source_groups = _resolve_explicit_source_groups(source, candidate_source_groups)

    if not query.strip() and target_project_key is None and not explicit_source_groups:
        return [], None, None

    id_filters, query_without_ids = _extract_id_filters(query)
    norm_q = _normalize_text(query_without_ids)

    source_groups, remaining = _extract_sources(norm_q, candidate_source_groups)
    for grp in explicit_source_groups:
        if grp not in source_groups:
            source_groups.append(grp)
    time_intent, query_order, remaining = _extract_time_intent(remaining)
    kw = _strip_conversational_noise(remaining)

    # 剥离尾随的泛指“项目”修饰词（如“土豆兄弟项目” -> “土豆兄弟”）
    if kw and kw != "项目" and kw.endswith("项目") and len(kw) > 2:
        cand_kw = kw[:-2].strip()
        if cand_kw:
            kw = cand_kw
    elif kw and kw.startswith("项目 ") and len(kw) > 3:
        kw = kw[3:].strip()
    elif kw == "项目" and (target_project_key or source_groups or id_filters):
        kw = ""

    # When explicit ID, source, or project constraints are present, a lone generic carrier noun
    # is structural framing rather than a text keyword.
    if (id_filters or source_groups or target_project_key) and kw in _GENERIC_CARRIER_NOUNS:
        kw = ""

    if not kw and not id_filters and not source_groups and target_project_key is None:
        return [], time_intent, None

    primary_kw, synonym_variants = _expand_synonyms(kw) if kw else ("", [])
    token_units = _tokenize_with_synonyms(primary_kw) if kw else []
    kw_project_key = canonical_project_key(kw, alias_groups=alias_groups) if kw else None
    version_constraints = _extract_version_constraints(query)
    version_stripped_kw = _strip_version_phrases(primary_kw) if (version_constraints and primary_kw) else ""
    vs_primary, vs_synonyms = (
        _expand_synonyms(version_stripped_kw)
        if version_stripped_kw and version_stripped_kw != primary_kw
        else ("", [])
    )
    vs_tokens = _tokenize_with_synonyms(vs_primary) if vs_primary else []

    filtered_base: list[tuple[int, dict[str, Any], ProjectInfo]] = []
    scored: list[_MatchRecord] = []

    for idx, row in enumerate(row_list):
        if not _matches_source(row.get("source", ""), source_groups):
            continue
        if not _matches_ids(row, id_filters):
            continue
        if version_constraints and not _row_matches_versions(row, version_constraints):
            continue

        proj_info = extract_project_info(row, alias_groups=alias_groups)

        if target_project_key is not None and not project_keys_match(
            proj_info.project_key, target_project_key
        ):
            continue

        filtered_base.append((idx, row, proj_info))

        if not kw:
            ts_info = extract_row_timestamp(row, target_tz=target_tz)
            # Explicit ID / source / project lookup without extra text keywords
            if id_filters:
                scored.append(
                    _MatchRecord(
                        score=90.0,
                        index=idx,
                        row=row,
                        matched_field="id",
                        match_type="id_exact",
                        project_info=proj_info,
                        timestamp_info=ts_info,
                    )
                )
            elif target_project_key is not None:
                scored.append(
                    _MatchRecord(
                        score=85.0,
                        index=idx,
                        row=row,
                        matched_field="project",
                        match_type="project_filter",
                        project_info=proj_info,
                        timestamp_info=ts_info,
                    )
                )
            else:
                scored.append(
                    _MatchRecord(
                        score=80.0,
                        index=idx,
                        row=row,
                        matched_field="source",
                        match_type="source_only",
                        project_info=proj_info,
                        timestamp_info=ts_info,
                    )
                )
            continue

        # Tier-1：全字段确定性词法 / 别名 / 路径名 / 文件名 / 项目名匹配
        best_score = 0.0
        best_field = "name"
        best_type = "none"

        fields = _row_search_fields(row, proj_info)
        for fname, ftext, weight, _ in fields:
            raw_sc, raw_type = _score_text_with_type(
                ftext, primary_kw, synonym_variants, token_units
            )
            if raw_sc > 0.0:
                weighted = raw_sc * weight
                if weighted > best_score:
                    best_score = weighted
                    best_field = fname
                    best_type = raw_type

        if best_score == 0.0 and vs_primary:
            for fname, ftext, weight, _ in fields:
                raw_sc, raw_type = _score_text_with_type(
                    ftext, vs_primary, vs_synonyms, vs_tokens
                )
                if raw_sc > 0.0:
                    weighted = raw_sc * weight * 0.96
                    if weighted > best_score:
                        best_score = weighted
                        best_field = fname
                        best_type = f"version_locked_{raw_type}"

        if best_score == 0.0 and version_constraints and not vs_primary:
            # 纯版本号查询（如“第2版”或“v2”），已通过 _row_matches_versions 严格锁定
            best_score = 88.0
            best_field = "version"
            best_type = "version_exact"

        if (
            proj_info.project_key is not None
            and kw_project_key
            and project_keys_match(proj_info.project_key, kw_project_key)
        ):
            if 82.0 > best_score:
                best_score = 82.0
                best_field = "project"
                best_type = "project_exact"

        # 跨字段组合匹配：如用户无空格连写「项目名+标题/正文词」，拆解后跨字段全命中
        if best_score == 0.0 and primary_kw:
            path_parts = extract_path_components(row)
            raw_anchors = (
                proj_info.project,
                proj_info.raw_label,
                path_parts.get("parent_dir"),
                row.get("title"),
            )
            anchor_candidates: list[str] = []
            for raw_a in raw_anchors:
                if isinstance(raw_a, str) and raw_a.strip():
                    a_norm = _normalize_text(raw_a)
                    if a_norm and len(a_norm) >= 2 and a_norm in primary_kw and a_norm != primary_kw:
                        anchor_candidates.append(a_norm)
            if anchor_candidates:
                combined_text = " ".join(ft for fn, ft, _, _ in fields if fn != "secondary")
                for anchor in sorted(set(anchor_candidates), key=len, reverse=True):
                    rest = _SPACE_RE.sub(" ", primary_kw.replace(anchor, " ")).strip()
                    if rest and rest in combined_text:
                        best_score = 68.0
                        best_field = "cross_field"
                        best_type = "cross_field_exact"
                        break

        if best_score > 0.0:
            ts_info = extract_row_timestamp(row, target_tz=target_tz)
            scored.append(
                _MatchRecord(
                    score=best_score,
                    index=idx,
                    row=row,
                    matched_field=best_field,
                    match_type=best_type,
                    project_info=proj_info,
                    timestamp_info=ts_info,
                )
            )

    # Tier-2：仅当 Tier-1 确定性词法无命中时，启用拼音全拼 / 首字母 / 同音错字 / 编辑距离容错
    if not scored and kw and filtered_base:
        for idx, row, proj_info in filtered_base:
            best_score = 0.0
            best_field = "name"
            best_type = "none"
            fields = _row_search_fields(row, proj_info)
            for fname, ftext, weight, is_short_meta in fields:
                # secondary 含完整绝对路径字符串，不参与拼音/错字模糊以免路径系统词误撞
                if fname == "secondary":
                    continue
                f_sc, f_type = _score_pinyin_and_fuzzy(
                    ftext,
                    primary_kw,
                    synonym_variants,
                    is_short_metadata=is_short_meta,
                )
                if f_sc > 0.0:
                    weighted = f_sc * weight
                    if weighted > best_score:
                        best_score = weighted
                        best_field = fname
                        best_type = f_type
            if best_score > 0.0:
                ts_info = extract_row_timestamp(row, target_tz=target_tz)
                scored.append(
                    _MatchRecord(
                        score=best_score,
                        index=idx,
                        row=row,
                        matched_field=best_field,
                        match_type=best_type,
                        project_info=proj_info,
                        timestamp_info=ts_info,
                    )
                )

    # Tier-3：可选本地向量候选召回（仅在词法与拼音模糊均无命中且显式开启/提供 embed_fn 时触发）
    if not scored and kw and filtered_base and (enable_vector or embed_fn is not None):
        filtered_rows = [
            (idx, row, proj_info, extract_row_timestamp(row, target_tz=target_tz))
            for idx, row, proj_info in filtered_base
        ]
        scored = _vector_fallback_candidates(
            kw,
            filtered_rows,
            embed_fn=embed_fn,
            vector_threshold=vector_threshold,
        )

    effective_order: str | None = None
    if isinstance(order, str) and order.strip().lower() in ("asc", "desc"):
        effective_order = order.strip().lower()
    elif query_order in ("asc", "desc"):
        effective_order = query_order
    elif time_intent == "earliest":
        effective_order = "asc"
    elif time_intent in ("latest", "timeline"):
        effective_order = "desc"

    if effective_order == "asc":
        scored.sort(
            key=lambda item: (
                0 if item.timestamp_info is not None else 1,
                item.timestamp_info.epoch_ms if item.timestamp_info is not None else 0,
                -item.score,
                item.index,
            )
        )
    elif effective_order == "desc":
        scored.sort(
            key=lambda item: (
                0 if item.timestamp_info is not None else 1,
                -(item.timestamp_info.epoch_ms if item.timestamp_info is not None else 0),
                -item.score,
                item.index,
            )
        )
    else:
        # Preserve M1 default ordering: relevance score descending, then original order
        scored.sort(key=lambda item: (-item.score, item.index))

    return scored, time_intent, effective_order


def search(
    query: str,
    rows: Iterable[dict[str, Any]],
    *,
    project: str | None = None,
    source: str | None = None,
    order: str | None = None,
    alias_groups: Sequence[tuple[str, ...]] | None = None,
    target_tz: tzinfo | None = None,
    enable_vector: bool = False,
    embed_fn: Callable[[Sequence[str]], list[list[float]] | None] | None = None,
    vector_threshold: float = 0.72,
) -> list[Any]:
    """Search rows by query and return matching row IDs sorted by relevance or timeline."""
    records, _, _ = _search_detailed(
        query,
        rows,
        project=project,
        source=source,
        order=order,
        alias_groups=alias_groups,
        target_tz=target_tz,
        enable_vector=enable_vector,
        embed_fn=embed_fn,
        vector_threshold=vector_threshold,
    )
    return [record.row["id"] for record in records]


def _display_source(row: dict[str, Any]) -> str:
    raw = row.get("source")
    if isinstance(raw, str) and raw.strip():
        return raw.strip()
    return "未知来源"


def _canonical_source_key(source_label: str) -> str:
    src_norm = _normalize_text(source_label)
    if not src_norm:
        return "unknown"
    for canonical, aliases in SOURCE_ALIASES.items():
        if any(alias in src_norm for alias in aliases):
            return canonical
    return src_norm


def _build_disambiguation_question(records: Sequence[_MatchRecord]) -> str:
    """Build a follow-up question using only source, IDs, project, and timestamp, never leaking record text."""
    distinct_sources: list[str] = []
    seen_display: set[str] = set()
    canonical_keys: set[str] = set()

    for rec in records:
        src = _display_source(rec.row)
        canonical_keys.add(_canonical_source_key(src))
        if src not in seen_display:
            seen_display.add(src)
            distinct_sources.append(src)

    options: list[str] = []
    for i, rec in enumerate(records, start=1):
        meta_parts: list[str] = []
        if rec.project_info.project:
            meta_parts.append(f"项目:{rec.project_info.project}")
        if rec.timestamp_info is not None:
            meta_parts.append(f"时间:{rec.timestamp_info.iso_local}")
        meta_suffix = f" [{' / '.join(meta_parts)}]" if meta_parts else ""
        options.append(f"{i}. 来源「{_display_source(rec.row)}」 (id={rec.row['id']}){meta_suffix}")
    options_text = "；".join(options)

    if len(canonical_keys) > 1:
        sources_text = "、".join(distinct_sources)
        return (
            f"找到 {len(records)} 条匹配记录，分别来自不同来源（{sources_text}），"
            f"请确认您要找哪一个来源的记录：{options_text}"
        )

    source_desc = " / ".join(distinct_sources)
    return (
        f"在来源「{source_desc}」下找到 {len(records)} 条匹配记录，"
        f"请确认您要找具体哪一条：{options_text}"
    )


def _build_evidence(records: Sequence[_MatchRecord]) -> list[dict[str, Any]]:
    return [
        {
            "id": rec.row["id"],
            "name": rec.row.get("name", ""),
            "source": _display_source(rec.row),
            "project": rec.project_info.project,
            "timestamp": rec.timestamp_info.iso_local if rec.timestamp_info is not None else None,
            "matched_field": rec.matched_field,
            "match_type": rec.match_type,
        }
        for rec in records
    ]


def _build_records_timeline(records: Sequence[_MatchRecord]) -> list[dict[str, Any]]:
    """Build safe timeline metadata entries from matched records (never includes body text)."""
    return [
        {
            "id": str(rec.row["id"]),
            "source": _display_source(rec.row),
            "project": rec.project_info.project,
            "project_key": rec.project_info.project_key,
            "timestamp": rec.timestamp_info.iso_local if rec.timestamp_info is not None else None,
            "epoch_ms": rec.timestamp_info.epoch_ms if rec.timestamp_info is not None else None,
        }
        for rec in records
    ]


def _resolve_common_project(records: Sequence[_MatchRecord]) -> str | None:
    keys = {
        compact_project_key(rec.project_info.project_key) or rec.project_info.project_key
        for rec in records
        if rec.project_info.project_key
    }
    if len(keys) != 1:
        return None
    for rec in records:
        if rec.project_info.project:
            return rec.project_info.project
    return None


def resolve(
    query: str,
    rows: Iterable[dict[str, Any]],
    *,
    project: str | None = None,
    source: str | None = None,
    order: str | None = None,
    alias_groups: Sequence[tuple[str, ...]] | None = None,
    target_tz: tzinfo | None = None,
    enable_vector: bool = False,
    embed_fn: Callable[[Sequence[str]], list[list[float]] | None] | None = None,
    vector_threshold: float = 0.72,
) -> dict[str, Any]:
    """Resolve query against rows without guessing a single match by similarity.

    Returns a dictionary containing M1 core keys and M2 backward-compatible extensions:
    - status: "FOUND" (unique match), "ASK" (multiple candidates), or "UNKNOWN" (no match)
    - ids: list of matched row IDs sorted by relevance or timeline
    - question: source-aware disambiguation question when status == "ASK", else None
    - quote: None at search layer (verified quote is only populated after evidence validation)
    - evidence_valid: False at search layer (set by evidence verifier)
    - evidence: structured match evidence for matched rows
    - project: unified logical project name when uniquely determined, else None
    - timestamp: normalized local ISO8601 timestamp for FOUND (or head record), else None
    - timeline: safe timeline metadata list (no body text)
    """
    records, time_intent, _ = _search_detailed(
        query,
        rows,
        project=project,
        source=source,
        order=order,
        alias_groups=alias_groups,
        target_tz=target_tz,
        enable_vector=enable_vector,
        embed_fn=embed_fn,
        vector_threshold=vector_threshold,
    )

    if not records:
        return {
            "status": "UNKNOWN",
            "ids": [],
            "question": None,
            "quote": None,
            "evidence_valid": False,
            "evidence": [],
            "project": None,
            "timestamp": None,
            "timeline": [],
        }

    timeline = _build_records_timeline(records)

    if len(records) == 1:
        only = records[0]
        return {
            "status": "FOUND",
            "ids": [only.row["id"]],
            "question": None,
            "quote": None,
            "evidence_valid": False,
            "evidence": _build_evidence(records),
            "project": only.project_info.project,
            "timestamp": only.timestamp_info.iso_local if only.timestamp_info is not None else None,
            "timeline": timeline,
        }

    # 多候选情况下，仅在单一来源且存在明确单点时间意图（latest/earliest）且极值时间唯一时才收敛为 FOUND；
    # 单点极值严格按有效 epoch_ms 的 max/min 判定，不受 order 展示排序方向影响；
    # 跨来源冲突、无时间戳、时间戳并列或纯时间线查询均严格保持 ASK，不泄露正文、不瞎猜。
    distinct_canonical_sources = {
        _canonical_source_key(_display_source(rec.row)) for rec in records
    }
    if time_intent in ("latest", "earliest") and len(distinct_canonical_sources) == 1:
        timed_records = [rec for rec in records if rec.timestamp_info is not None]
        if timed_records:
            target_epoch = (
                max(rec.timestamp_info.epoch_ms for rec in timed_records)
                if time_intent == "latest"
                else min(rec.timestamp_info.epoch_ms for rec in timed_records)
            )
            winners = [
                rec for rec in timed_records if rec.timestamp_info.epoch_ms == target_epoch
            ]
            if len(winners) == 1:
                winner = winners[0]
                return {
                    "status": "FOUND",
                    "ids": [winner.row["id"]],
                    "question": None,
                    "quote": None,
                    "evidence_valid": False,
                    "evidence": _build_evidence([winner]),
                    "project": winner.project_info.project,
                    "timestamp": winner.timestamp_info.iso_local,
                    "timeline": timeline,
                }

    # Multiple candidates: never pick a single winner by similarity score.
    ids = [rec.row["id"] for rec in records]
    common_project = _resolve_common_project(records)
    head_ts = records[0].timestamp_info.iso_local if records[0].timestamp_info is not None else None
    return {
        "status": "ASK",
        "ids": ids,
        "question": _build_disambiguation_question(records),
        "quote": None,
        "evidence_valid": False,
        "evidence": _build_evidence(records),
        "project": common_project,
        "timestamp": head_ts,
        "timeline": timeline,
    }


if __name__ == "__main__":
    demo_rows = [
        {"id": "1", "name": "Brotato 无尽流派攻略", "source": "Antigravity"},
        {"id": "2", "name": "土豆兄弟", "source": "反重力"},
        {"id": "3", "name": "Slay the Spire 观者卡组", "source": "Codex"},
        {"id": "4", "name": "杀戮尖塔", "source": "Codex"},
    ]
    for q in ("帮我找一下反重力里的土豆兄弟", "查一下codex的杀戮尖塔", "找土豆兄弟"):
        print(f"{q} -> search={search(q, demo_rows)} | resolve={resolve(q, demo_rows)}")
