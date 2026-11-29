"""First-run demo content and procedural placeholder contact sheets.

The sample prompts are original demo writing informed by public prompt
conventions (subject → action → lens → light → texture).  Placeholder images
are intentionally abstract and clearly marked as placeholders; no third-party
image files are bundled.
"""

from __future__ import annotations

import math
import random
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageOps

from .config import Config
from .store import Character, ImageAsset, Prompt, serialize_character, serialize_prompt
from .utils import atomic_write_json, atomic_write_text, safe_slug

TAXONOMY: dict[str, Any] = {
    "version": 1,
    "dimensions": [
        {
            "id": "people",
            "name": "人群",
            "hint": "按人物的年龄与性别定位主体；一张图可同时属于相邻年龄层。",
            "values": [
                {"name": "少女", "aliases": ["女孩", "少女感", "teen girl", "girl"]},
                {"name": "少年", "aliases": ["男孩", "少年感", "teen boy", "boy"]},
                {"name": "女童", "aliases": ["小女孩", "女娃", "little girl", "child"]},
                {"name": "男童", "aliases": ["小男孩", "男娃", "little boy"]},
                {"name": "女性青年", "aliases": ["年轻女性", "女青年", "青年女性", "young woman"]},
                {"name": "男性青年", "aliases": ["年轻男性", "男青年", "青年男性", "young man"]},
                {"name": "女性中年", "aliases": ["中年女性", "妈妈", "woman in her 40s"]},
                {"name": "男性中年", "aliases": ["中年男性", "爸爸", "man in his 40s"]},
                {"name": "女性老人", "aliases": ["老奶奶", "老年女性", "外婆", "elderly woman"]},
                {"name": "男性老人", "aliases": ["老爷爷", "老年男性", "爷爷", "elderly man"]},
            ],
        },
        {
            "id": "style",
            "name": "画风",
            "hint": "媒介、渲染方式与视觉语言，决定整张图的“材质”。",
            "values": [
                {"name": "漫画风", "aliases": ["日漫", "赛璐璐", "漫画", "anime", "manga"]},
                {"name": "真人风", "aliases": ["写实", "摄影", "photorealistic", "realistic"]},
                {"name": "Q版", "aliases": ["二头身", "chibi", "卡通", "cute"]},
                {"name": "水彩绘本", "aliases": ["水彩", "绘本", "children's book", "watercolor"]},
                {"name": "国风工笔", "aliases": ["国风", "工笔", "新中式", "chinese painting"]},
                {"name": "3D渲染", "aliases": ["3D", "CG", "渲染", "octane", "blender"]},
                {"name": "像素艺术", "aliases": ["pixel art", "16bit", "像素"]},
                {"name": "胶片摄影", "aliases": ["胶片", "film", "analog", "35mm"]},
            ],
        },
        {
            "id": "shot",
            "name": "镜头",
            "hint": "景别、机位与焦段。竖幅人像常与特写、半身组合。",
            "values": [
                {"name": "特写", "aliases": ["close up", "近景"]},
                {"name": "半身像", "aliases": ["半身", "medium shot"]},
                {"name": "全身像", "aliases": ["全身", "full body"]},
                {"name": "环境人像", "aliases": ["环境肖像", "environmental portrait"]},
                {"name": "俯拍", "aliases": ["高角度", "bird's eye", "top view"]},
                {"name": "低角度", "aliases": ["仰拍", "low angle"]},
                {"name": "过肩镜头", "aliases": ["过肩", "over the shoulder"]},
                {"name": "广角", "aliases": ["wide angle", "24mm"]},
            ],
        },
        {
            "id": "scene",
            "name": "场景",
            "hint": "人物所在的空间与环境线索。",
            "values": [
                {"name": "城市夜景", "aliases": ["夜景", "city night", "都市夜晚"]},
                {"name": "自然旷野", "aliases": ["山野", "旷野", "wilderness", "nature"]},
                {"name": "室内", "aliases": ["indoor", "房间", "interior"]},
                {"name": "雨幕", "aliases": ["雨夜", "下雨", "rain", "rainy"]},
                {"name": "海岸", "aliases": ["海边", "沙滩", "coast", "beach"]},
                {"name": "幻想空间", "aliases": ["奇幻", "架空", "fantasy", "surreal"]},
            ],
        },
        {
            "id": "light",
            "name": "光线",
            "hint": "光的方向、色温与反差，比形容词更能控制画面。",
            "values": [
                {"name": "黄金时刻", "aliases": ["golden hour", "黄昏", "夕阳光"]},
                {"name": "逆光", "aliases": ["backlight", "轮廓光", "rim light"]},
                {"name": "伦勃朗光", "aliases": ["Rembrandt", "侧光"]},
                {"name": "霓虹", "aliases": ["neon", "霓虹灯"]},
                {"name": "柔光", "aliases": ["soft light", "漫射光", "窗光"]},
                {"name": "低调黑金", "aliases": ["low key", "暗调", "黑金"]},
            ],
        },
        {
            "id": "mood",
            "name": "情绪",
            "hint": "人物的内在温度。用动作和留白写，不要只写“有情绪”。",
            "values": [
                {"name": "安静", "aliases": ["平静", "quiet", "calm"]},
                {"name": "元气", "aliases": ["活力", "energetic", "cheerful"]},
                {"name": "孤独", "aliases": ["lonely", "寂寥", "solitude"]},
                {"name": "神秘", "aliases": ["mysterious", "未知"]},
                {"name": "温柔", "aliases": ["gentle", "柔软"]},
                {"name": "坚定", "aliases": ["resolute", "倔强", "determined"]},
            ],
        },
        {
            "id": "aspect",
            "name": "画幅",
            "hint": "画幅决定裁切和用途。生成前先定，后期少返工。",
            "values": [
                {"name": "1:1", "aliases": ["方形", "square"]},
                {"name": "3:4", "aliases": ["竖幅", "portrait 3:4"]},
                {"name": "4:3", "aliases": ["横幅", "landscape 4:3"]},
                {"name": "16:9", "aliases": ["宽银幕", "widescreen"]},
                {"name": "9:16", "aliases": ["手机竖屏", "vertical"]},
            ],
        },
        {
            "id": "composition",
            "name": "构图",
            "hint": "元素如何被安排在画框里。",
            "values": [
                {"name": "中心构图", "aliases": ["居中", "centered"]},
                {"name": "三分法", "aliases": ["rule of thirds", "三分"]},
                {"name": "对称构图", "aliases": ["对称", "symmetry"]},
                {"name": "框架构图", "aliases": ["框架", "framing"]},
                {"name": "留白", "aliases": ["负空间", "negative space"]},
            ],
        },
        {
            "id": "use",
            "name": "用途",
            "hint": "从产出物倒推提示词密度与画幅。",
            "values": [
                {"name": "角色设定", "aliases": ["人设", "character design"]},
                {"name": "场景概念", "aliases": ["概念图", "concept art"]},
                {"name": "海报", "aliases": ["poster", "封面"]},
                {"name": "分镜", "aliases": ["storyboard", "镜头设计"]},
                {"name": "头像", "aliases": ["avatar", "profile"]},
            ],
        },
        {
            "id": "era",
            "name": "年代",
            "hint": "时代质感：服装、器物、色彩与介质。",
            "values": [
                {"name": "当代", "aliases": ["现代", "contemporary", "modern"]},
                {"name": "复古", "aliases": ["怀旧", "retro", "vintage", "90s"]},
                {"name": "近未来", "aliases": ["科幻", "near future", "sci-fi"]},
                {"name": "架空古代", "aliases": ["古风", "古代", "fantasy ancient"]},
            ],
        },
    ],
}

DEFAULT_NEGATIVE = "多余手指, 肢体畸形, 面部崩坏, 塑料皮肤, 过度磨皮, 低清晰度, 过曝, 文字, 水印, 签名, 裁切错误"

SAMPLE_PROMPTS: list[dict[str, Any]] = [
    {
        "title": "放学后的窗边",
        "people": ["少女"], "style": ["漫画风"], "shot": ["半身像"], "scene": ["室内"],
        "light": ["柔光"], "mood": ["安静"], "aspect": ["3:4"], "composition": ["三分法"],
        "use": ["角色设定"], "era": ["当代"],
        "tags": ["教室", "放学后", "赛璐璐", "窗光", "青春"],
        "prompt": "日系漫画插画，一位十七岁少女坐在放学后的空教室里，校服袖口松松挽起，侧脸望向被夕阳照亮的窗。画面使用干净利落的赛璐璐上色与细线勾边，窗框切割出安静的三分构图，空气里有细小尘埃。克制表情，眼神略微放空，发梢被风轻轻掀起。背景保留大面积安静的教室空间，细腻网点纸质感，低饱和暖灰与橘色，电影感构图，无文字。",
        "notes": "赛璐璐人物＋大面积背景留白。想要更“日漫”可把镜头改为特写、画幅 3:4。",
    },
    {
        "title": "海风经过她的侧脸",
        "people": ["少女"], "style": ["真人风", "胶片摄影"], "shot": ["特写"], "scene": ["海岸"],
        "light": ["黄金时刻", "逆光"], "mood": ["温柔"], "aspect": ["3:4"], "composition": ["中心构图"],
        "use": ["海报"], "era": ["当代"],
        "tags": ["海边", "黄昏", "85mm", "胶片", "特写"],
        "prompt": "电影感人像摄影，一位十六七岁的少女站在黄昏的海边，微湿的长发被海风吹到脸侧。85mm 镜头近距离特写，浅景深，皮肤保留自然纹理和小雀斑，眼神柔软直视镜头。黄金时刻的侧逆光勾出发丝边缘，海面虚化成金色光斑，胶片颗粒和轻微色差，真实、克制、不摆拍。构图留出上方呼吸空间。",
        "notes": "真实皮肤质感优先，负向词里“过度磨皮”必须保留。",
    },
    {
        "title": "草莓牛奶与午后",
        "people": ["少女"], "style": ["Q版"], "shot": ["全身像"], "scene": ["室内"],
        "light": ["柔光"], "mood": ["元气"], "aspect": ["1:1"], "composition": ["中心构图"],
        "use": ["头像"], "era": ["当代"],
        "tags": ["二头身", "草莓牛奶", "厨房", "贴纸感", "可爱"],
        "prompt": "Q版二维插画，二头身左右的少女抱着比她脸还大的草莓牛奶纸盒，站在铺着阳光的厨房地板上。圆润线条、柔软赛璐璐上色、脸颊有淡淡腮红，动作夸张但可爱，嘴角沾了一点奶泡。背景是简化的橱柜与绿植，奶油白、草莓粉和薄荷绿配色，柔光，边缘干净，贴纸质感，适合做头像或表情包，无文字。",
        "notes": "Q 版的关键是“圆润线条＋简化背景”，不要把脸画成写实比例。",
    },
    {
        "title": "天桥上的逆风少年",
        "people": ["少年"], "style": ["漫画风"], "shot": ["全身像"], "scene": ["城市夜景"],
        "light": ["霓虹"], "mood": ["坚定"], "aspect": ["9:16"], "composition": ["低角度"],
        "use": ["分镜"], "era": ["近未来"],
        "tags": ["天桥", "雨夜", "霓虹", "少年感", "分镜"],
        "prompt": "青年漫画分镜，一位十七岁少年站在雨后的城市天桥中央，校服外套被风鼓起，右手攥紧背包肩带，抬头看向远处高架列车的灯带。低角度竖构图，人物全身，背景是青蓝色霓虹招牌与潮湿反光的路面，强烈透视消失点。粗细分明的墨线与网点阴影，冷蓝与信号橙对撞，姿态坚定，带一点孤注一掷的少年感，画面有速度线和雨滴，无对白。",
        "notes": "竖屏分镜：低机位＋消失点。视频化时适合“缓慢推近＋风吹衣角”。",
    },
    {
        "title": "末班车之前",
        "people": ["少年"], "style": ["真人风"], "shot": ["环境人像"], "scene": ["雨幕"],
        "light": ["低调黑金"], "mood": ["孤独"], "aspect": ["16:9"], "composition": ["框架构图"],
        "use": ["场景概念"], "era": ["当代"],
        "tags": ["雨夜", "公交站", "电影感", "黑金", "环境人像"],
        "prompt": "电影环境人像，一个十八岁少年站在深夜公交站牌下，连帽卫衣的帽子半扣，肩头被雨打湿。35mm 广角，人物偏画面右侧，左侧是发光的空洞站牌与雨丝，用玻璃候车亭形成自然框架。低调黑金调色，面部只有一侧被暖色灯箱照亮，背景压暗，空气中有细密雨点与轻微镜头眩光，真实皮肤、电影级颗粒，孤独但不悲情。",
        "notes": "宽银幕场景概念，左侧可以后期放片名。避免广告牌出现可读文字。",
    },
    {
        "title": "捡贝壳的小小探险家",
        "people": ["女童"], "style": ["水彩绘本"], "shot": ["全身像"], "scene": ["海岸"],
        "light": ["柔光"], "mood": ["元气"], "aspect": ["4:3"], "composition": ["留白"],
        "use": ["角色设定"], "era": ["当代"],
        "tags": ["水彩", "儿童绘本", "海边", "贝壳", "留白"],
        "prompt": "温暖的水彩儿童绘本插画，一个七八岁的女童穿着黄色雨靴和背带裤，在退潮后的沙滩上弯腰捡贝壳，另一只手拎着小铁桶。人物全身，侧后方视角，纸张纹理与水彩晕染清晰，颜料边缘自然渗开。背景只保留低矮的海浪线和淡淡的云，大面积留白。柔和的蜜桃色、海水蓝和沙色，安全、明亮、充满好奇心，无文字。",
        "notes": "儿童角色始终以安全、日常、明亮的场景呈现；这是绘本设定稿。",
    },
    {
        "title": "云朵上的小灯官",
        "people": ["女童"], "style": ["Q版"], "shot": ["半身像"], "scene": ["幻想空间"],
        "light": ["柔光"], "mood": ["温柔"], "aspect": ["1:1"], "composition": ["中心构图"],
        "use": ["头像"], "era": ["架空古代"],
        "tags": ["双丸子头", "纸灯笼", "云朵", "幻想", "黏土绘本"],
        "prompt": "Q版幻想绘本插画，一个六岁女童扎着双丸子头，穿改良的月白小襦裙，怀里抱着一盏会发光的纸灯笼，坐在柔软的云朵边缘。半身像，圆脸、明亮眼睛、两三头身比例，柔光从灯笼里透出来，给脸颊染上暖金色。背景是简化成色块的星空与漂浮的小岛，奶油蓝、月白、暖金，质地像细腻的黏土绘本质感，温柔而安全，无文字。",
        "notes": "做头像时 1:1，做封面时改 3:4；云朵边缘保留柔和笔触。",
    },
    {
        "title": "阁楼里的秘密基地",
        "people": ["女童"], "style": ["漫画风"], "shot": ["环境人像"], "scene": ["室内"],
        "light": ["黄金时刻"], "mood": ["安静"], "aspect": ["3:4"], "composition": ["框架构图"],
        "use": ["场景概念"], "era": ["复古"],
        "tags": ["阁楼", "橘猫", "旧地图", "欧漫", "夕阳"],
        "prompt": "复古儿童漫画插画，一个九岁女童盘腿坐在阁楼地毯上，周围摊着旧地图、彩色蜡笔和一只打盹的橘猫。环境人像，从阁楼小窗斜射进来的金色夕阳形成框架光，尘埃在光柱里漂浮。干净的欧漫线条，低饱和暖棕与奶油黄，细节丰富但不过度写实，神情专注安静，保留童年的秘密感。木地板纹理、旧纸箱和贴纸细节，无文字。",
        "notes": "环境叙事：猫、地图、蜡笔各给一点信息，但不要抢主体。",
    },
    {
        "title": "追着纸飞机跑过草坡",
        "people": ["男童"], "style": ["漫画风"], "shot": ["全身像"], "scene": ["自然旷野"],
        "light": ["黄金时刻"], "mood": ["元气"], "aspect": ["16:9"], "composition": ["三分法"],
        "use": ["分镜"], "era": ["当代"],
        "tags": ["草坡", "纸飞机", "奔跑", "美漫", "夏天"],
        "prompt": "明亮的美式漫画分镜，一个八岁男童穿蓝色短袖和运动短裤，张开双臂沿着夏日草坡奔跑，追一只向右飞出的白纸飞机。全身动态姿势，三分法构图，草坡、远山和云层分成三层。粗线条、平涂色块、少量速度线，阳光从侧后方照亮青草边缘。祖母绿、天空蓝、暖黄，充满能量与自由感，安全健康的儿童形象，无文字。",
        "notes": "横向分镜留出运动方向；做视频可用跟拍＋纸张翻飞。",
    },
    {
        "title": "会呼吸的森林地图",
        "people": ["男童"], "style": ["水彩绘本"], "shot": ["半身像"], "scene": ["幻想空间"],
        "light": ["柔光"], "mood": ["神秘"], "aspect": ["4:3"], "composition": ["留白"],
        "use": ["角色设定"], "era": ["架空古代"],
        "tags": ["草帽", "森林地图", "萤火", "湿画法", "童话"],
        "prompt": "童话水彩绘本，一个约七岁的男童戴着过大的草帽，双手捧着一张边缘发光的森林地图，地图上的河流像活物一样缓缓流动。半身像，身体微微前倾，眼睛睁大，神情好奇而屏息。背景是若隐若现的蕨类植物与萤火，水彩湿画法晕染，深绿、苔藓青与萤火金，局部留白像雾气。安全、神秘、不说教，儿童主角，无文字。",
        "notes": "“边缘发光”和“河流流动”是后续视频化的天然动效点。",
    },
    {
        "title": "纸箱宇航员",
        "people": ["男童"], "style": ["Q版"], "shot": ["特写"], "scene": ["室内"],
        "light": ["柔光"], "mood": ["神秘"], "aspect": ["1:1"], "composition": ["对称构图"],
        "use": ["头像"], "era": ["当代"],
        "tags": ["纸箱头盔", "宇航员", "儿童房", "蜡笔", "认真脸"],
        "prompt": "Q版二维插画特写，一个六岁男童把纸箱扣在头上当作宇航员头盔，箱子上用蜡笔画着歪歪扭扭的星星，只露出亮晶晶的眼睛和咬紧的下唇。半身近景，正面略低的视角，背景是儿童房里散落的积木和一张月亮贴纸海报。奶油黄、纸箱棕、深蓝，柔和窗光，圆润线条，认真又滑稽的表情，像一张角色头像贴纸，无文字。",
        "notes": "表情是主角：认真到好笑。不要把手画进画面，避开手指难点。",
    },
    {
        "title": "霓虹雨里的一秒",
        "people": ["女性青年"], "style": ["真人风"], "shot": ["特写"], "scene": ["雨幕"],
        "light": ["霓虹"], "mood": ["孤独"], "aspect": ["3:4"], "composition": ["中心构图"],
        "use": ["海报"], "era": ["近未来"],
        "tags": ["便利店", "雨夜", "霓虹", "电影人像", "疲惫"],
        "prompt": "电影感夜景人像，一位二十五岁左右的女性站在便利店屋檐下躲雨，黑色风衣领口竖起，侧脸被青红色霓虹切成两半。85mm 特写，浅景深，雨水在玻璃和发丝上形成细小高光。真实皮肤纹理，轻微眼袋和没来得及补的口红，神情平静而疲惫；背景是失焦的街灯与雨帘。赛博都市的克制配色，青蓝、洋红、湿沥青黑，胶片颗粒，极简构图，无文字。",
        "notes": "霓虹只做双色，避免整个画面被紫红光污染。真实感来自“不完美”。",
    },
    {
        "title": "鹤影照寒潭",
        "people": ["女性青年"], "style": ["国风工笔"], "shot": ["半身像"], "scene": ["幻想空间"],
        "light": ["柔光"], "mood": ["温柔"], "aspect": ["9:16"], "composition": ["留白"],
        "use": ["海报"], "era": ["架空古代"],
        "tags": ["新中式", "工笔重彩", "白鹤", "寒潭", "银簪"],
        "prompt": "新中式工笔重彩人物画，一位二十出头的女性穿月白与黛青交叠的长衫，发间只簪一支素银鹤羽，侧身立于薄雾笼罩的寒潭边，指尖停在半空去接一缕落下的光。半身像，背景大面积绢本留白，远处一只白鹤掠过水面，水波用极细的游丝描。矿物颜料般的低饱和石青、蛤白和一点朱砂，优雅、克制、安静，绢面纹理清晰，无文字。",
        "notes": "国风色的关键是低饱和矿物色和绢本肌理，不需要堆金饰。",
    },
    {
        "title": "午夜冲洗店",
        "people": ["女性青年"], "style": ["胶片摄影"], "shot": ["环境人像"], "scene": ["雨幕"],
        "light": ["低调黑金"], "mood": ["神秘"], "aspect": ["16:9"], "composition": ["框架构图"],
        "use": ["场景概念"], "era": ["复古"],
        "tags": ["胶片", "暗房", "雨巷", "复古", "黑金"],
        "prompt": "1990 年代胶片摄影质感，一位二十八岁左右的女性站在一间红色暗房外的雨夜巷口，手里夹着还未冲洗的胶卷信封。35mm 环境人像，人物在画面左三分之一，右侧是滴水的霓虹理发店灯箱，湿路面反射暖金与暗红。低调黑金调色，明显胶片颗粒、轻微漏光与色差，风衣肩线被雨打湿，表情隐藏在半明半暗里，怀旧、神秘、电影剧照感，无文字。",
        "notes": "适合做短片氛围图；生成视频时提示“雨丝落下＋灯箱轻微闪烁”。",
    },
    {
        "title": "深空信使",
        "people": ["女性青年"], "style": ["3D渲染"], "shot": ["全身像"], "scene": ["幻想空间"],
        "light": ["霓虹"], "mood": ["坚定"], "aspect": ["3:4"], "composition": ["中心构图"],
        "use": ["角色设定"], "era": ["近未来"],
        "tags": ["深空", "宇航服", "角色设定", "Octane", "冷调"],
        "prompt": "高完成度 3D 角色渲染，一位二十多岁的女性深空信使站在失重舱门前，身穿贴身的象牙白与深靛蓝技术服，肩部有半透明能量织物和细小发光回路，短靴固定在地面磁轨上。全身像，中心构图，人物表情坚定，风从舱门缝隙吹起短发。背景是深空港的冷青色结构光和洋红信号灯，次表面散射皮肤，布料微纤维细节，电影级体积光，Octane 质感，无文字。",
        "notes": "3D 角色设定占画面 65%，背景只给结构光和出口方向。",
    },
    {
        "title": "深夜修复师",
        "people": ["男性青年"], "style": ["真人风"], "shot": ["半身像"], "scene": ["室内"],
        "light": ["伦勃朗光"], "mood": ["安静"], "aspect": ["3:4"], "composition": ["三分法"],
        "use": ["头像"], "era": ["当代"],
        "tags": ["古籍修复", "工作室", "伦勃朗光", "手艺", "纪实"],
        "prompt": "真实电影人像，一位约三十岁的男性古籍修复师坐在工作室木桌前，手持细毛笔修补一页旧纸，侧身面向光源，衣袖沾着一点浆糊。半身像，三分法构图，伦勃朗光照亮半边脸，背景是压暗的书架和柔和暖色台灯。皮肤保留毛孔与胡茬，眼神专注安静，桌面上有镊子、宣纸纤维和放大镜。低饱和胡桃木色、米白、暗绿，中画幅质感，纪实而非摆拍，无文字。",
        "notes": "职业角色：手部动作即性格。不要让他看镜头。",
    },
    {
        "title": "雨巷里的送信人",
        "people": ["男性青年"], "style": ["漫画风"], "shot": ["全身像"], "scene": ["城市夜景"],
        "light": ["霓虹"], "mood": ["神秘"], "aspect": ["9:16"], "composition": ["低角度"],
        "use": ["分镜"], "era": ["近未来"],
        "tags": ["透明伞", "信使", "雨巷", "青年漫画", "霓虹"],
        "prompt": "暗色青年漫画，一位二十岁出头的男性信使撑一把透明伞穿过狭窄的霓虹小巷，黑色高领外套下露出金属质感的旧式邮差包，右手护着包，左手压低伞沿。全身像，低角度竖幅，雨幕与蒸汽管道构成前景，头顶交错电缆和青紫色招牌，脚步溅起水花。墨线利落，网点阴影，少量彩色网点，冷紫、青绿、少量警示黄，神秘、危险、故事感强，无对白无文字。",
        "notes": "竖屏动作分镜，透明伞和邮差包是两个可动画的锚点。",
    },
    {
        "title": "16-bit 山脊来信",
        "people": ["男性青年"], "style": ["像素艺术"], "shot": ["环境人像"], "scene": ["自然旷野"],
        "light": ["黄金时刻"], "mood": ["坚定"], "aspect": ["16:9"], "composition": ["三分法"],
        "use": ["场景概念"], "era": ["复古"],
        "tags": ["像素艺术", "山脊", "旅行者", "16bit", "落日"],
        "prompt": "精细的 16-bit 像素艺术场景，一位二十多岁的旅行者背对镜头站在山脊边缘，冲锋衣被风吹起，远处是层层叠叠的暖金色山脉与巨大落日。环境人像，人物占画面左下三分之一，右侧留给辽阔天空和一只飞鸟。像素颗粒清晰，使用限制色板：赭石、橙金、深松绿、暮紫，加入轻微抖动渐变和扫描线。呈现出 90 年代冒险游戏结尾画面的宁静与坚定，无文字。",
        "notes": "像素画注意限制色板和硬边；直接生成 16:9 比后期像素化更稳。",
    },
    {
        "title": "车窗上的侧脸",
        "people": ["男性青年"], "style": ["胶片摄影"], "shot": ["特写"], "scene": ["雨幕"],
        "light": ["柔光"], "mood": ["孤独"], "aspect": ["1:1"], "composition": ["中心构图"],
        "use": ["海报"], "era": ["当代"],
        "tags": ["夜班车", "车窗", "胶片颗粒", "侧脸", "孤独"],
        "prompt": "35mm 胶片特写，一位二十五岁左右的男性坐在夜班公交车最后一排，额头轻轻靠在起雾的车窗上，窗外雨水把路灯光拉成水平的光带。正侧面近景，他的眼睛半闭，呼吸在玻璃上留下小片雾。机舱内冷绿色反光与窗外暖橙色灯光交叠，明显高感光度颗粒，肤色真实，安静、疲惫而孤独。正方形构图，上方留出深色车顶空间，无文字。",
        "notes": "1:1 专辑封面感。车窗玻璃上的雨和雾比人物更容易出效果。",
    },
    {
        "title": "主厨的第四十年",
        "people": ["女性中年"], "style": ["真人风"], "shot": ["半身像"], "scene": ["室内"],
        "light": ["伦勃朗光"], "mood": ["坚定"], "aspect": ["3:4"], "composition": ["三分法"],
        "use": ["角色设定"], "era": ["当代"],
        "tags": ["主厨", "后厨", "成熟女性", "纪实", "岁月感"],
        "prompt": "纪实电影人像，一位四十八岁的女性主厨站在自家餐厅后厨，白色厨师服袖口卷起，手臂有细小烫痕，双手握着一把用了很多年的厨刀。半身像，三分法构图，伦勃朗光从一侧照亮她眼角细纹和坚定眼神，背景不锈钢设备被压暗，只有暖色出餐灯与蒸汽。真实皮肤质感、汗光、轻微疲态，不修饰年龄。深灰、钢银、暖橙，克制有力，无文字。",
        "notes": "成熟人物的年龄痕迹要保留；刀是职业符号，不指向攻击性。",
    },
    {
        "title": "山原上的授艺者",
        "people": ["女性中年"], "style": ["国风工笔"], "shot": ["环境人像"], "scene": ["自然旷野"],
        "light": ["黄金时刻"], "mood": ["温柔"], "aspect": ["16:9"], "composition": ["三分法"],
        "use": ["海报"], "era": ["架空古代"],
        "tags": ["山野", "师徒", "工笔", "秋日", "国风"],
        "prompt": "新中式绢本工笔，一位四十多岁的女性山野画师穿黛青与赭石色交叠的窄袖长衫，坐在秋日山原的矮石上教身旁少女辨认草叶。环境人像，人物偏右三分之一，左侧是细笔勾勒的芒草与远山，黄金时刻的暖光让绢面泛出蜜色。面部有自然岁月痕迹，神态从容温柔，衣料纹理与草叶脉络细密，矿物颜料淡雅，画面安静辽阔，无文字。",
        "notes": "双人物注意主次：中年画师为视觉中心，少女略后退。",
    },
    {
        "title": "天台上的电台主持人",
        "people": ["女性中年"], "style": ["漫画风"], "shot": ["全身像"], "scene": ["城市夜景"],
        "light": ["霓虹"], "mood": ["安静"], "aspect": ["9:16"], "composition": ["中心构图"],
        "use": ["分镜"], "era": ["近未来"],
        "tags": ["天台", "电台", "城市夜景", "成熟女性", "青年漫画"],
        "prompt": "都市青年漫画，一位约四十五岁的女性电台主持人站在高楼天台边缘，短发被夜风吹乱，穿宽松深色西装和运动鞋，手里拿着便携麦克风，脚下是散落的线缆和一台老式收音机。全身竖构图，人物居中，背景是层叠霓虹城市和巨大信号塔，青紫与冷橙对比。线条干净，网点阴影，情绪克制而自由，像一章结束前的静止镜头，无文字。",
        "notes": "天台边缘要注意安全构图，不要让姿态像要坠落；她是自由，不是绝望。",
    },
    {
        "title": "最后一通电话",
        "people": ["男性中年"], "style": ["真人风"], "shot": ["特写"], "scene": ["雨幕"],
        "light": ["低调黑金"], "mood": ["神秘"], "aspect": ["4:3"], "composition": ["中心构图"],
        "use": ["海报"], "era": ["当代"],
        "tags": ["电话亭", "雨夜", "黑色电影", "中年男性", "悬疑"],
        "prompt": "黑色电影风格人像特写，一位五十岁左右的男性站在深夜电话亭里，雨水顺着玻璃流下，把外面的街灯切成碎片。他的脸被听筒挡住一半，另一侧被暖黄灯泡照亮，风衣领口潮湿，眼神疲惫而警觉。85mm 浅景深，低调黑金调色，真实毛孔、灰白鬓角和未刮净的胡茬，胶片颗粒和轻微反光，强叙事悬疑感，4:3 构图，无文字。",
        "notes": "脸被听筒遮挡是叙事点，不要生成成“干净正面证件照”。",
    },
    {
        "title": "旧唱片的守店人",
        "people": ["男性中年"], "style": ["胶片摄影"], "shot": ["半身像"], "scene": ["室内"],
        "light": ["伦勃朗光"], "mood": ["孤独"], "aspect": ["3:4"], "composition": ["框架构图"],
        "use": ["角色设定"], "era": ["复古"],
        "tags": ["唱片店", "黑胶", "胶片", "中年", "怀旧"],
        "prompt": "1990 年代胶片摄影，一位四十七岁的男性唱片店主坐在柜台后，手肘撑着木台面，正在用软布擦拭一张黑胶唱片，身后是一排排塞满封套的木架。半身像，利用门框形成自然的框架构图，单一暖色吊灯提供伦勃朗光，背景沉入暗部。皮肤有真实纹路与轻微倦意，衬衫领子松着，安静、怀旧、带一点孤独。低饱和棕黄与暗绿，高颗粒，无文字。",
        "notes": "唱片封套不要出现可读文字，用色块和纹理代替。",
    },
    {
        "title": "和女儿一起放风筝",
        "people": ["男性中年", "女童"], "style": ["水彩绘本"], "shot": ["环境人像"], "scene": ["自然旷野"],
        "light": ["柔光"], "mood": ["温柔"], "aspect": ["16:9"], "composition": ["留白"],
        "use": ["场景概念"], "era": ["当代"],
        "tags": ["父女", "风筝", "春日", "水彩", "留白"],
        "prompt": "柔和的水彩绘本插画，一位四十多岁的父亲带年幼女儿在春日草坡上放一只燕子风筝，父亲半蹲着把线轴交到孩子手里。环境人像，人物在下三分之一，大片淡青色天空与湿画法云朵留白。父亲衣着朴素、表情耐心，孩子兴奋地仰头，动作自然安全。纸面纹理明显，铅笔线稿若隐若现，颜色以嫩绿、鹅黄、天空蓝为主，温柔、日常、无说教，无文字。",
        "notes": "非暴露、非成人化的儿童呈现；视线关系比面部细节更重要。",
    },
    {
        "title": "外婆的针线篮",
        "people": ["女性老人"], "style": ["真人风"], "shot": ["特写"], "scene": ["室内"],
        "light": ["柔光"], "mood": ["温柔"], "aspect": ["3:4"], "composition": ["中心构图"],
        "use": ["头像"], "era": ["当代"],
        "tags": ["外婆", "缝补", "窗光", "老年女性", "纪实"],
        "prompt": "纪实人像特写，一位七十八岁的女性坐在靠窗的藤椅上缝补一件旧衬衫，银白头发在脑后松松挽起，老花镜滑到鼻梁下方。近景半身，柔和的阴天窗光从左侧照进来，脸上有深刻的皱纹、老年斑和温暖的笑纹，手指关节因岁月而微微变形，动作稳。背景是模糊的针线篮、瓷茶杯和窗帘。真实自然，不美化年龄，米白、木棕、淡青，中画幅质感，无文字。",
        "notes": "负向词里加入“年轻化、磨皮”，否则模型容易把老年人物过度美化。",
    },
    {
        "title": "秋日菜园的下午",
        "people": ["女性老人"], "style": ["水彩绘本"], "shot": ["环境人像"], "scene": ["自然旷野"],
        "light": ["黄金时刻"], "mood": ["安静"], "aspect": ["4:3"], "composition": ["三分法"],
        "use": ["场景概念"], "era": ["当代"],
        "tags": ["老奶奶", "菜园", "秋日", "水彩", "生活感"],
        "prompt": "温暖的水彩绘本场景，一位八十岁左右的老奶奶戴着草帽，在秋日小菜园里慢慢给番茄浇水，脚边放着一只竹篮和一把旧剪刀。环境人像，人物在画面右侧三分之一，左侧是金黄色南瓜叶和木栅栏，夕阳从背面照来，轮廓柔和。湿画法晕染的叶片与纸张颗粒，颜色是蜂蜜金、南瓜橙、橄榄绿和旧木色，安静、丰盛、有生活气，无文字。",
        "notes": "菜园提供天然的黄绿色层次，注意不要把人物淹在背景里。",
    },
    {
        "title": "守灯人",
        "people": ["女性老人"], "style": ["国风工笔"], "shot": ["半身像"], "scene": ["幻想空间"],
        "light": ["柔光"], "mood": ["神秘"], "aspect": ["9:16"], "composition": ["留白"],
        "use": ["海报"], "era": ["架空古代"],
        "tags": ["守灯人", "云海", "银发", "工笔", "奇幻国风"],
        "prompt": "新中式工笔人物，一位年逾古稀的女性守灯人站在悬于云海之上的石灯龛旁，银发以木簪束起，深青色交领长袍外罩旧金纱衣，掌心托着一豆不灭的灯焰。半身像，背景是绢本留白与极淡的远山云气，灯焰投下柔光，照亮她平静的眼睛与深刻纹路。游丝描与矿物颜料，石青、旧金、墨黑，少量朱砂，神秘但不阴森，有岁月与守望的重量，无文字。",
        "notes": "奇幻国风不要变恐怖巫婆；表情是“守望”，不是“窥视”。",
    },
    {
        "title": "木匠的最后一堂课",
        "people": ["男性老人"], "style": ["真人风"], "shot": ["半身像"], "scene": ["室内"],
        "light": ["伦勃朗光"], "mood": ["坚定"], "aspect": ["3:4"], "composition": ["三分法"],
        "use": ["角色设定"], "era": ["当代"],
        "tags": ["木匠", "工作台", "老年男性", "手艺人", "伦勃朗光"],
        "prompt": "纪实电影人像，一位八十二岁的男性老木匠站在工作台前，手掌压在一块刨到一半的木料上，另一只手握着旧刨子。半身像，三分法构图，侧窗的伦勃朗光照亮他布满木屑的眉睫、深纹和稳定目光，背景是挂满凿子的木板墙与柔和暗部。皮肤与老年斑真实，指节粗大变形，眼神仍然坚定清醒。胡桃木色、米白、铁灰，轻微胶片颗粒，时间与手艺的重量，无文字。",
        "notes": "手和木料是画面核心；先确保手部结构再用“last lesson”的安静感。",
    },
    {
        "title": "潮水退去以后",
        "people": ["男性老人"], "style": ["胶片摄影"], "shot": ["环境人像"], "scene": ["海岸"],
        "light": ["黄金时刻"], "mood": ["孤独"], "aspect": ["16:9"], "composition": ["留白"],
        "use": ["分镜"], "era": ["复古"],
        "tags": ["海岸", "老人", "望远镜", "胶片", "剪影"],
        "prompt": "1970 年代胶片摄影，一位八十岁左右的男性老人独自坐在海边旧木桩上，深色呢帽压得很低，手里握着一只旧望远镜，望向退潮后的海平线。环境人像，人物位于画面左侧，右侧大面积留给金色海面与低飞海鸟，黄金时刻逆光，老人和木桩形成剪影边缘，衣料细节仍在暗部可辨。明显胶片颗粒、轻微偏色和暗角，宁静、辽阔、带一点孤独，无文字。",
        "notes": "横屏留白极重要。用胶片偏色和暗角增强年代感。",
    },
    {
        "title": "修表人的霓虹窗",
        "people": ["男性老人"], "style": ["漫画风"], "shot": ["特写"], "scene": ["城市夜景"],
        "light": ["霓虹"], "mood": ["安静"], "aspect": ["1:1"], "composition": ["框架构图"],
        "use": ["头像"], "era": ["近未来"],
        "tags": ["修表师", "霓虹", "近未来", "单目放大镜", "老人"],
        "prompt": "近未来都市漫画特写，一位七十五岁的男性修表师坐在狭小的街边铺子里，眼睛夹着单目放大镜，手里捏着一枚发光的微型机械芯。近景头像，利用铺子窗户形成框架构图，玻璃外是失焦的青色与洋红霓虹，内部只有一盏暖黄工作灯照亮他脸上的深纹和专注眼神。细密墨线、克制网点、冷暖强对比，背景有悬浮的旧广告字影，安静、专注、有旧世界温度，无文字。",
        "notes": "单目放大镜是识别点；窗前冷暖分割会让头像很有记忆点。",
    },
    {
        "title": "周末烘焙失败现场",
        "people": ["女性青年"], "style": ["Q版"], "shot": ["全身像"], "scene": ["室内"],
        "light": ["柔光"], "mood": ["元气"], "aspect": ["1:1"], "composition": ["中心构图"],
        "use": ["头像"], "era": ["当代"],
        "tags": ["烘焙", "曲奇", "围裙", "Q版", "幽默"],
        "prompt": "Q版二维插画，一位二十多岁的女性系着过大的格纹围裙，站在一片狼藉的厨房里，双手端着一盘形状歪歪扭扭但看起来很香的曲奇，鼻尖沾着面粉，露出尴尬又自豪的笑。全身像，二点五头身，圆润线条与软糯赛璐璐上色，背景简化成烤箱、打蛋器和飘着的小面粉云。奶油黄、莓果红、薄荷绿，柔光，贴纸般干净轮廓，轻松幽默，无文字。",
        "notes": "轻喜剧场景，手部可以简化成端盘的连指手套式造型以规避畸形。",
    },
]

# Image sequence (1-based) -> prompt sequence (1-based)
IMAGE_PROMPT_MAP = [1, 2, 5, 6, 7, 9, 12, 13, 14, 16, 17, 20, 21, 23, 24, 26, 27, 29, 30, 32]

PALETTES = {
    "漫画风": ("#1b2238", "#e4573f", "#f1d5a8", "#7f93b8"),
    "真人风": ("#1a1713", "#8c5b3f", "#d8b98d", "#4e5a5a"),
    "Q版": ("#f5d9b8", "#ee7f83", "#9fd6c8", "#5a5550"),
    "水彩绘本": ("#c9e0df", "#e9ce9a", "#8fb39d", "#6f8a92"),
    "国风工笔": ("#1f2924", "#c6b58b", "#b64e37", "#69827a"),
    "3D渲染": ("#101829", "#c94f78", "#56c7cf", "#e6c88b"),
    "像素艺术": ("#151b33", "#e8873d", "#d6c38d", "#4b8068"),
    "胶片摄影": ("#191713", "#b3783f", "#d9c3a0", "#57655d"),
}

ASPECT_SIZES = {
    "1:1": (1200, 1200),
    "3:4": (1200, 1600),
    "4:3": (1600, 1200),
    "16:9": (1600, 900),
    "9:16": (900, 1600),
}

FONT_CANDIDATES = {
    "serif": [
        r"C:\Windows\Fonts\NotoSerifSC-VF.ttf",
        r"C:\Windows\Fonts\STZHONGS.TTF",
        r"C:\Windows\Fonts\simsun.ttc",
    ],
    "sans": [
        r"C:\Windows\Fonts\NotoSansSC-VF.ttf",
        r"C:\Windows\Fonts\msyh.ttc",
        r"C:\Windows\Fonts\simhei.ttf",
    ],
    "mono": [
        r"C:\Windows\Fonts\CascadiaMono.ttf",
        r"C:\Windows\Fonts\consola.ttf",
    ],
}


def _font(kind: str, size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    for candidate in FONT_CANDIDATES[kind]:
        if Path(candidate).exists():
            try:
                return ImageFont.truetype(candidate, size)
            except OSError:
                continue
    return ImageFont.load_default()


def _hex(color: str) -> tuple[int, int, int]:
    color = color.lstrip("#")
    return tuple(int(color[i : i + 2], 16) for i in (0, 2, 4))  # type: ignore[return-value]


def _mix(a: tuple[int, int, int], b: tuple[int, int, int], t: float) -> tuple[int, int, int]:
    return tuple(round(a[i] * (1 - t) + b[i] * t) for i in range(3))  # type: ignore[return-value]


def _draw_wrapped(
    draw: ImageDraw.ImageDraw,
    text: str,
    xy: tuple[int, int],
    font: ImageFont.FreeTypeFont | ImageFont.ImageFont,
    fill: tuple[int, int, int, int],
    max_width: int,
    line_gap: int = 10,
    max_lines: int = 2,
) -> int:
    lines: list[str] = []
    current = ""
    for char in text:
        candidate = current + char
        if draw.textlength(candidate, font=font) <= max_width or not current:
            current = candidate
        else:
            lines.append(current)
            current = char
            if len(lines) >= max_lines:
                break
    if current and len(lines) < max_lines:
        lines.append(current)
    if not lines:
        return xy[1]
    joined = "".join(lines)
    if len(joined) < len(text):
        last = lines[-1]
        while last and draw.textlength(last + "…", font=font) > max_width:
            last = last[:-1]
        lines[-1] = last + "…"
    y = xy[1]
    for line in lines:
        draw.text((xy[0], y), line, font=font, fill=fill)
        bbox = draw.textbbox((0, 0), line, font=font)
        y += (bbox[3] - bbox[1]) + line_gap
    return y


def _make_background(width: int, height: int, palette: tuple[str, str, str, str], seed: int) -> Image.Image:
    rng = random.Random(seed)
    dark, accent, paper, secondary = (_hex(color) for color in palette)
    base = Image.new("RGB", (width, height), _mix(dark, secondary, 0.25))
    gradient_draw = ImageDraw.Draw(base)
    for y in range(height):
        t = y / max(1, height - 1)
        row_color = _mix(_mix(dark, secondary, 0.18), _mix(dark, accent, 0.35), t * 0.55)
        gradient_draw.line((0, y, width, y), fill=row_color)

    glow = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    gdraw = ImageDraw.Draw(glow)
    for index in range(3):
        radius = int(width * rng.uniform(0.28, 0.55))
        cx = int(width * rng.uniform(0.15, 0.85))
        cy = int(height * rng.uniform(0.16, 0.75))
        color = accent if index % 2 == 0 else paper
        alpha = rng.randint(34, 72)
        gdraw.ellipse((cx - radius, cy - radius, cx + radius, cy + radius), fill=(*color, alpha))
    glow = glow.filter(ImageFilter.GaussianBlur(radius=width // 12))
    base = Image.alpha_composite(base.convert("RGBA"), glow).convert("RGB")

    # Soft horizon into a darker floor.
    overlay = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    odraw = ImageDraw.Draw(overlay)
    horizon = int(height * 0.68)
    odraw.rectangle((0, horizon, width, height), fill=(*_mix(dark, secondary, 0.2), 92))
    odraw.line((0, horizon, width, horizon), fill=(*paper, 32), width=max(1, width // 600))
    overlay = overlay.filter(ImageFilter.GaussianBlur(radius=max(2, width // 220)))
    base = Image.alpha_composite(base.convert("RGBA"), overlay).convert("RGB")
    return base


def _draw_figure(
    draw: ImageDraw.ImageDraw,
    width: int,
    height: int,
    palette: tuple[str, str, str, str],
    style: str,
    seed: int,
) -> None:
    rng = random.Random(seed + 99)
    dark, accent, paper, secondary = (_hex(color) for color in palette)
    silhouette = _mix(dark, (8, 8, 8), 0.45)
    cx = int(width * rng.uniform(0.53, 0.66))
    halo_r = int(width * rng.uniform(0.16, 0.22))
    halo_cy = int(height * rng.uniform(0.36, 0.42))
    draw.ellipse(
        (cx - halo_r, halo_cy - halo_r, cx + halo_r, halo_cy + halo_r),
        fill=(*paper, 16),
    )
    if any(style_name in style for style_name in ("Q版", "水彩绘本")):
        head_r = int(width * rng.uniform(0.105, 0.135))
        head_cy = int(height * 0.43)
        body_w = int(head_r * 2.5)
        body_top = head_cy + int(head_r * 0.58)
        body_bottom = int(height * 0.84)
        # Skirt-like rounded body, arms and feet make the Q silhouette readable.
        draw.ellipse(
            (cx - body_w * 0.75, head_cy + int(head_r * 0.7), cx - body_w * 0.48, body_bottom - int(head_r * 0.4)),
            fill=(*silhouette, 205),
        )
        draw.ellipse(
            (cx + body_w * 0.48, head_cy + int(head_r * 0.7), cx + body_w * 0.75, body_bottom - int(head_r * 0.4)),
            fill=(*silhouette, 205),
        )
        draw.rounded_rectangle(
            (cx - body_w // 2, body_top, cx + body_w // 2, body_bottom),
            radius=body_w // 2,
            fill=(*silhouette, 218),
        )
        draw.ellipse(
            (cx - head_r, head_cy - head_r, cx + head_r, head_cy + head_r),
            fill=(*silhouette, 228),
        )
        if rng.random() > 0.45:
            draw.ellipse(
                (cx - head_r * 1.15, head_cy - head_r * 0.8, cx + head_r * 1.15, head_cy + head_r * 1.15),
                fill=(*silhouette, 190),
            )
        draw.arc(
            (cx - head_r, head_cy - head_r, cx + head_r, head_cy + head_r),
            start=205, end=325, fill=(*paper, 100), width=max(2, width // 300),
        )
    else:
        head_r = int(width * rng.uniform(0.050, 0.066))
        head_cy = int(height * rng.uniform(0.35, 0.43))
        neck_top = head_cy + int(head_r * 0.74)
        shoulder_y = head_cy + int(head_r * 1.34)
        body_bottom = int(height * 0.905)
        body_w = int(head_r * rng.uniform(4.4, 5.4))
        waist_y = head_cy + int((body_bottom - head_cy) * 0.56)
        long_hair = rng.random() > 0.42
        if long_hair:
            hair_bottom = min(waist_y - int(head_r * 0.5), shoulder_y + int(head_r * 2.2))
            draw.polygon(
                [
                    (cx - head_r * 1.32, head_cy - int(head_r * 0.3)),
                    (cx - head_r * 0.9, head_cy + int(head_r * 0.45)),
                    (cx - head_r * 0.98, hair_bottom),
                    (cx + head_r * 0.98, hair_bottom),
                    (cx + head_r * 0.9, head_cy + int(head_r * 0.45)),
                    (cx + head_r * 1.32, head_cy - int(head_r * 0.3)),
                ],
                fill=(*silhouette, 238),
            )
        # Neck.
        draw.rounded_rectangle(
            (cx - int(head_r * 0.25), neck_top, cx + int(head_r * 0.25), shoulder_y + int(head_r * 0.3)),
            radius=max(2, head_r // 5),
            fill=(*silhouette, 235),
        )
        # Neck, shoulders, waist and a little weight at the hem: a human read,
        # not a rectangular pawn.
        body_points = [
            (cx - int(head_r * 0.42), shoulder_y - int(head_r * 0.22)),
            (cx - int(body_w * 0.40), shoulder_y + int(head_r * 0.37)),
            (cx - int(body_w * 0.50), shoulder_y + int(head_r * 0.92)),
            (cx - int(body_w * 0.38), waist_y),
            (cx - int(body_w * 0.32), waist_y + int(head_r * 0.55)),
            (cx - int(body_w * 0.42), body_bottom),
            (cx + int(body_w * 0.42), body_bottom),
            (cx + int(body_w * 0.32), waist_y + int(head_r * 0.55)),
            (cx + int(body_w * 0.38), waist_y),
            (cx + int(body_w * 0.50), shoulder_y + int(head_r * 0.92)),
            (cx + int(body_w * 0.40), shoulder_y + int(head_r * 0.37)),
            (cx + int(head_r * 0.42), shoulder_y - int(head_r * 0.22)),
        ]
        draw.polygon(body_points, fill=(*silhouette, 228))
        # Arms hanging close to the torso.
        arm_width = max(3, int(head_r * 0.44))
        for side in (-1, 1):
            start = (cx + side * int(body_w * 0.38), shoulder_y + int(head_r * 0.55))
            end = (cx + side * int(body_w * 0.48), waist_y + int(head_r * 0.95))
            draw.line((start, end), fill=(*silhouette, 220), width=arm_width)
            draw.ellipse(
                (end[0] - arm_width // 2, end[1] - arm_width // 2,
                 end[0] + arm_width // 2, end[1] + arm_width // 2),
                fill=(*silhouette, 220),
            )
        draw.ellipse(
            (cx - head_r, head_cy - head_r, cx + head_r, head_cy + head_r),
            fill=(*silhouette, 238),
        )
        if not long_hair:
            draw.arc(
                (cx - head_r * 0.92, head_cy - head_r * 1.02, cx + head_r * 0.92, head_cy + head_r * 0.52),
                start=178, end=362, fill=(*silhouette, 238), width=max(3, head_r // 3),
            )
        # Rim light: enough to make the silhouette sit in an environment.
        draw.arc(
            (cx - head_r, head_cy - head_r, cx + head_r, head_cy + head_r),
            start=195, end=320, fill=(*paper, 94), width=max(2, width // 360),
        )
        draw.line(
            (
                cx + int(body_w * 0.37), shoulder_y + int(head_r * 0.7),
                cx + int(body_w * 0.29), waist_y + int(head_r * 0.45),
            ),
            fill=(*paper, 42), width=max(1, width // 600),
        )


def _decorate(
    image: Image.Image,
    style: str,
    palette: tuple[str, str, str, str],
    seed: int,
) -> Image.Image:
    width, height = image.size
    rng = random.Random(seed + 7)
    dark, accent, paper, secondary = (_hex(color) for color in palette)
    layer = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    draw = ImageDraw.Draw(layer)

    if style == "漫画风":
        step = max(10, width // 90)
        for y in range(0, height, step):
            for x in range(0, width, step):
                if (x // step + y // step) % 2 == 0:
                    draw.ellipse((x, y, x + 2, y + 2), fill=(*paper, 24))
        for index in range(7):
            x = int(width * rng.uniform(0.0, 0.9))
            y = int(height * rng.uniform(0.1, 0.8))
            draw.line((x, y, x + rng.randint(-width // 4, width // 4), y - rng.randint(30, height // 3)),
                      fill=(*paper, rng.randint(16, 32)), width=max(1, width // 500))
    elif style == "像素艺术":
        block = max(16, width // 32)
        for index in range(46):
            x = rng.randrange(0, width, block)
            y = rng.randrange(0, height, block)
            color = accent if index % 3 == 0 else paper
            draw.rectangle((x, y, x + block, y + block), fill=(*color, rng.randint(12, 34)))
    elif style == "国风工笔":
        for index in range(4):
            y = int(height * (0.2 + index * 0.16))
            draw.line((int(width * 0.07), y, int(width * 0.93), y), fill=(*paper, 18), width=1)
        # distant ink mountains
        draw.polygon(
            [
                (0, int(height * 0.82)),
                (int(width * 0.18), int(height * 0.67)),
                (int(width * 0.32), int(height * 0.81)),
                (int(width * 0.55), int(height * 0.61)),
                (int(width * 0.8), int(height * 0.8)),
                (width, int(height * 0.68)),
                (width, height),
                (0, height),
            ],
            fill=(*_mix(dark, secondary, 0.3), 75),
        )
    elif style in {"真人风", "胶片摄影"}:
        # light leak / halation
        leak = Image.new("RGBA", (width, height), (0, 0, 0, 0))
        ldraw = ImageDraw.Draw(leak)
        for index in range(2):
            ldraw.ellipse(
                (width * rng.uniform(0.55, 0.8), height * rng.uniform(0.1, 0.45),
                 width * rng.uniform(1.05, 1.25), height * rng.uniform(0.5, 0.8)),
                fill=(*accent, rng.randint(22, 44)),
            )
        layer = Image.alpha_composite(layer, leak.filter(ImageFilter.GaussianBlur(width // 18)))
    elif style == "水彩绘本":
        wash = Image.new("RGBA", (width, height), (0, 0, 0, 0))
        wdraw = ImageDraw.Draw(wash)
        for index in range(6):
            r = int(width * rng.uniform(0.08, 0.22))
            x = rng.randint(r, width - r)
            y = rng.randint(r, height - r)
            wdraw.ellipse((x - r, y - r, x + r, y + r), fill=(*rng.choice([accent, secondary, paper]), 28))
        layer = Image.alpha_composite(layer, wash.filter(ImageFilter.GaussianBlur(width // 40)))
    elif style == "3D渲染":
        center = (int(width * 0.62), int(height * 0.35))
        for index in range(4):
            r = int(width * (0.16 + index * 0.1))
            draw.ellipse(
                (center[0] - r, center[1] - r, center[0] + r, center[1] + r),
                outline=(*accent, 26 + index * 5), width=max(1, width // 450),
            )
        draw.line((0, int(height * 0.8), width, int(height * 0.55)), fill=(*accent, 42), width=max(1, width // 400))
    elif style == "Q版":
        for index in range(16):
            x = rng.randint(0, width)
            y = rng.randint(0, int(height * 0.75))
            r = rng.randint(3, max(5, width // 150))
            draw.ellipse((x, y, x + r, y + r), fill=(*paper, rng.randint(24, 60)))

    # Top + bottom light shaping.
    shade = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    sdraw = ImageDraw.Draw(shade)
    sdraw.rectangle((0, 0, width, int(height * 0.22)), fill=(5, 5, 5, 35))
    sdraw.rectangle((0, int(height * 0.62), width, height), fill=(5, 5, 5, 112))
    layer = Image.alpha_composite(layer, shade)

    image = Image.alpha_composite(image.convert("RGBA"), layer).convert("RGB")

    # Grain keeps the procedural sheet from looking too vector-clean.
    noise = Image.effect_noise((width, height), 14).convert("L")
    noise_rgba = Image.merge("RGBA", (noise, noise, noise, Image.new("L", (width, height), 18)))
    image = Image.alpha_composite(image.convert("RGBA"), noise_rgba).convert("RGB")
    return image


def _frame(
    image: Image.Image,
    seq: int,
    prompt: dict[str, Any],
) -> Image.Image:
    width, height = image.size
    canvas = Image.new("RGB", (width, height), (18, 17, 14))
    margin = max(20, width // 38)
    canvas.paste(image, (0, 0))
    draw = ImageDraw.Draw(canvas, "RGBA")
    paper = (239, 232, 216, 205)
    muted = (226, 218, 201, 132)

    # Film crop marks, outer rule.
    draw.rectangle((margin, margin, width - margin, height - margin), outline=(236, 228, 211, 88),
                   width=max(1, width // 720))
    tick = max(12, width // 50)
    for (x, y, dx, dy) in (
        (margin, margin, 1, 1), (width - margin, margin, -1, 1),
        (margin, height - margin, 1, -1), (width - margin, height - margin, -1, -1),
    ):
        draw.line((x, y, x + tick * dx, y), fill=(*paper[:3], 195), width=2)
        draw.line((x, y, x, y + tick * dy), fill=(*paper[:3], 195), width=2)

    # Perforation strip on one edge, a nod to contact sheets.
    if seq % 2 == 0:
        for y in range(margin + 18, height - margin - 16, max(32, height // 34)):
            draw.rounded_rectangle(
                (margin // 3, y, margin // 3 + margin // 3, y + margin // 5),
                radius=3, fill=(230, 222, 207, 33),
            )

    mono = _font("mono", max(13, width // 64))
    serif = _font("serif", max(50, width // 16))
    title_font = _font("serif", max(34, min(int(width * 0.052), int(height * 0.046))))
    sans = _font("sans", max(15, width // 62))
    small = _font("sans", max(13, width // 72))

    draw.text((margin + 20, margin + 24), f"DARKROOM ARCHIVE / SAMPLE {seq:02d}", font=mono,
              fill=(236, 228, 211, 156))
    draw.text((margin + 20, margin + 24 + max(24, width // 55)),
              "PROCEDURAL PLACEHOLDER · 程序化占位", font=small, fill=(236, 228, 211, 106))

    # Enormous, quiet index figure.
    index_text = f"{seq:02d}"
    index_font = _font("serif", max(170, width // 5))
    draw.text((width - margin - draw.textlength(index_text, font=index_font) - 18, height * 0.13),
              index_text, font=index_font, fill=(238, 228, 209, 28))

    # Bottom caption block.
    bottom_h = int(height * 0.28)
    gradient = Image.new("RGBA", (width, bottom_h), (0, 0, 0, 0))
    gdraw = ImageDraw.Draw(gradient)
    for y in range(bottom_h):
        alpha = int(196 * (y / max(1, bottom_h - 1)) ** 1.4)
        gdraw.line((0, y, width, y), fill=(12, 11, 9, alpha))
    canvas.paste(Image.alpha_composite(canvas.crop((0, height - bottom_h, width, height)).convert("RGBA"), gradient).convert("RGB"),
                 (0, height - bottom_h))

    draw = ImageDraw.Draw(canvas, "RGBA")
    x = margin + 24
    max_text_width = width - margin * 2 - 48
    style_name = " / ".join(prompt["style"])
    people = " · ".join(prompt["people"])
    draw.text((x, height - bottom_h + 28), f"{people}  /  {style_name}", font=sans,
              fill=(*_hex(PALETTES[prompt["style"][0]][1]), 240))
    title_y = height - bottom_h + 28 + max(26, width // 42)
    title_y = _draw_wrapped(draw, prompt["title"], (x, title_y), title_font, (243, 236, 221, 238),
                            max_text_width, line_gap=max(4, width // 220), max_lines=2)
    meta = f"{' · '.join(prompt['shot'])}   {' · '.join(prompt['light'])}   {' · '.join(prompt['aspect'])}   No.{seq:04d}"
    draw.text((x, height - margin - 34), meta, font=sans, fill=muted)
    draw.text((x, height - margin - 16), "非 AI 生成结果 · 仅用于界面与检索演示", font=small,
              fill=(225, 216, 199, 94))
    return canvas


def _make_placeholder(
    target: Path,
    prompt: dict[str, Any],
    seq: int,
    width: int,
    height: int,
) -> None:
    palette = PALETTES[prompt["style"][0]]
    image = _make_background(width, height, palette, seed=seq * 37 + 5)
    image = _decorate(image, prompt["style"][0], palette, seed=seq * 53 + 11)
    draw = ImageDraw.Draw(image, "RGBA")
    _draw_figure(draw, width, height, palette, prompt["style"][0], seed=seq * 17 + 19)
    image = _frame(image, seq, prompt)
    image.save(target, "JPEG", quality=91, optimize=True, progressive=True)


def _write_placeholder_image(
    config: Config,
    seq: int,
    prompt_seq: int,
    prompt: dict[str, Any],
    created: str,
) -> ImageAsset:
    aspect = prompt["aspect"][0] if prompt["aspect"] else "3:4"
    width, height = ASPECT_SIZES.get(aspect, (1200, 1600))
    title = f"{prompt['title']} · 程序占位"
    stem = f"{seq:04d}-{safe_slug(prompt['title'], 'sample', 48)}"
    image_file = f"{stem}.jpg"
    thumb_file = f"{stem}.jpg"
    _make_placeholder(config.images_dir / image_file, prompt, seq, width, height)
    with Image.open(config.images_dir / image_file) as opened:
        thumb = opened.copy()
        thumb.thumbnail((560, 560), Image.Resampling.LANCZOS)
        thumb.convert("RGB").save(config.thumb_dir / thumb_file, "JPEG", quality=86, optimize=True)

    categories = {
        "人群": prompt["people"], "画风": prompt["style"], "镜头": prompt["shot"],
        "场景": prompt["scene"], "光线": prompt["light"], "情绪": prompt["mood"],
        "画幅": prompt["aspect"], "构图": prompt["composition"], "用途": prompt["use"],
        "年代": prompt["era"],
    }
    raw = {
        "id": f"i{seq:04d}",
        "seq": seq,
        "file": image_file,
        "thumb": thumb_file,
        "title": title,
        "promptId": f"p{prompt_seq:04d}",
        "categories": categories,
        "tags": prompt["tags"] + ["程序占位"],
        "source": "placeholder",
        "model": "procedural-placeholder-v1",
        "width": width,
        "height": height,
        "created": created,
        "updated": created,
        "favorite": seq in {1, 5, 12, 26},
        "videoIds": [],
        "originalName": "",
        "provider": {"note": "程序化占位样张，非 AI 生成"},
    }
    atomic_write_json(config.images_dir / f"{stem}.json", raw)
    return ImageAsset(
        id=f"i{seq:04d}", seq=seq, file=image_file, thumb=thumb_file, title=title,
        prompt_id=f"p{prompt_seq:04d}", categories=categories, tags=raw["tags"],
        source="placeholder", model="procedural-placeholder-v1", width=width, height=height,
        created=created, updated=created, favorite=raw["favorite"],
    )


def seed_vault(config: Config, force: bool = False) -> None:
    marker = config.vault_dir / ".seeded"
    if marker.exists() and not force:
        if not config.taxonomy_file.exists():
            atomic_write_json(config.taxonomy_file, TAXONOMY)
        return
    if not config.taxonomy_file.exists():
        atomic_write_json(config.taxonomy_file, TAXONOMY)

    existing_prompts = list(config.prompts_dir.glob("*.md"))
    if existing_prompts and not force:
        marker.write_text("existing vault\n", encoding="utf-8")
        return

    base = datetime.now() - timedelta(days=23)
    image_by_prompt: dict[int, str] = {}
    for image_seq, prompt_seq in enumerate(IMAGE_PROMPT_MAP, start=1):
        image_by_prompt[prompt_seq] = f"i{image_seq:04d}"

    for index, sample in enumerate(SAMPLE_PROMPTS, start=1):
        created = (base + timedelta(days=index * 0.6, hours=(index * 3) % 10)).isoformat(timespec="seconds")
        categories = {
            "人群": sample["people"], "画风": sample["style"], "镜头": sample["shot"],
            "场景": sample["scene"], "光线": sample["light"], "情绪": sample["mood"],
            "画幅": sample["aspect"], "构图": sample["composition"], "用途": sample["use"],
            "年代": sample["era"],
        }
        prompt = Prompt(
            id=f"p{index:04d}",
            seq=index,
            title=sample["title"],
            categories=categories,
            tags=sample["tags"],
            favorite=index in {1, 2, 5, 12, 13, 20, 26, 29},
            source="示例库 · 原创编写",
            image_ids=[image_by_prompt[index]] if index in image_by_prompt else [],
            created=created,
            updated=created,
            prompt=sample["prompt"],
            negative=sample.get("negative") or DEFAULT_NEGATIVE,
            notes=sample["notes"],
        )
        prompt.path = f"{index:04d}-{safe_slug(prompt.title, 'prompt', 56)}.md"
        atomic_write_text(config.prompts_dir / prompt.path, serialize_prompt(prompt))

    for image_seq, prompt_seq in enumerate(IMAGE_PROMPT_MAP, start=1):
        sample = SAMPLE_PROMPTS[prompt_seq - 1]
        created = (base + timedelta(days=prompt_seq * 0.6, hours=1)).isoformat(timespec="seconds")
        _write_placeholder_image(config, image_seq, prompt_seq, sample, created)

    marker.write_text("seeded 2026\n", encoding="utf-8")


CHARACTER_SAMPLES: list[dict[str, Any]] = [
    {
        "name": "林见夏",
        "people": ["少女"],
        "tags": ["十七岁", "青灰短发", "旧校服", "克制", "城南高中"],
        "favorite": True,
        "one_liner": "把心事折进纸船，放进雨后的排水沟。",
        "appearance": "十七岁，身形清瘦，肤色偏白。青灰色齐肩短发，发尾不齐，左侧别一枚旧银色发卡。眼睛细长，眼尾略微下垂，右眉尾有一道很浅的旧疤。不笑时看起来比实际年龄安静。",
        "outfit": "洗得发白的藏青校服外套，袖口挽到小臂；里面是灰色连帽衫。左肩背一只磨损的帆布书包，拉链上挂着一枚褪色的橘子汽水盖。",
        "personality": "不太主动说话，但回答问题很认真。紧张时会用拇指摩挲书包背带。遇到不公平的事会先沉默两秒，然后突然很直接。",
        "background": "城南高中二年级。父母在城北开一间小洗衣店，她放学后偶尔去帮忙。喜欢在旧教学楼天台看雨，讨厌被人突然叫住。",
        "notes": "示例人物卡。真正生成时，建议同时锁定：青灰齐肩短发、右侧眉尾浅疤、橘子汽水盖、藏青校服。",
        "prompt_titles": ["放学后的窗边", "海风经过她的侧脸"],
    },
    {
        "name": "周野",
        "people": ["少年"],
        "tags": ["十八岁", "黑色短发", "末班车", "倔强", "雨夜"],
        "favorite": False,
        "one_liner": "总坐最后一班车，因为那班车允许他不解释。",
        "appearance": "十八岁，肩背薄而挺，肤色偏深。黑色短发被雨打湿时容易贴在前额，左边眉骨有一颗小痣。下颌线明显，眼神直，习惯微微皱眉。",
        "outfit": "黑色连帽卫衣洗得发灰，帽子边缘有磨损；深色工装裤，旧白色运动鞋。右手腕戴一根磨破的黑色编织绳，肩头常背一只半旧的邮差包。",
        "personality": "嘴硬，行动比语言快。不喜欢被同情，也不擅长道谢。真正紧张时会把帽檐压低，半张脸藏进阴影里。",
        "background": "刚满十八岁，在城北夜班公交站附近打零工。母亲在南方，父亲常年不在家。他习惯把一天里没说完的话留到末班车上。",
        "notes": "示例人物卡。雨夜场景优先保持：黑色短发、眉骨痣、黑色编织手绳、半旧邮差包。",
        "prompt_titles": ["末班车之前", "天桥上的逆风少年"],
    },
    {
        "name": "沈砚",
        "people": ["男性青年"],
        "tags": ["三十岁", "修复师", "圆框眼镜", "安静", "旧书"],
        "favorite": False,
        "one_liner": "替别人修补旧纸，自己的房间却一直没收拾。",
        "appearance": "三十岁上下，中等身量，背微微前倾。黑色短发，鬓角有一点早白。窄长脸，戴细银边圆框眼镜，眼下有淡青色的疲惫。右手食指有一层薄茧。",
        "outfit": "深灰色棉麻衬衫，袖口永远卷到小臂；藏蓝围裙上沾着浆糊的浅色痕迹。左手无配饰，右手腕一块表盘有裂痕的旧机械表。",
        "personality": "语速慢，习惯先听完再回答。专注时几乎感觉不到外界，手指动作极稳。不太会拒绝别人，但会用自己的节奏把事拖到不能再拖。",
        "background": "城南旧书修复工作室的独立修复师，接私人藏书和档案馆的零活。大学时学过古籍保护，后来退出了课题组。房间里的灯每天开到凌晨两点。",
        "notes": "示例人物卡。生成时锁定：细银圆框眼镜、鬓角早白、右手食指薄茧、裂表盘旧表。",
        "prompt_titles": ["深夜修复师"],
    },
    {
        "name": "苏弦",
        "people": ["女性中年"],
        "tags": ["四十八岁", "主厨", "短白发", "坚定", "后厨"],
        "favorite": False,
        "one_liner": "灶台前没有秘密，火候会替所有人说实话。",
        "appearance": "四十八岁，身形利落，站姿很直。花白短发剪到耳后，眉骨高，眼尾有自然笑纹。手臂和手背有零星细小烫痕，虎口有一道旧刀疤。",
        "outfit": "白色厨师服，袖子挽到手肘，领口别着一枚磨旧的银色小鲸鱼胸针。深灰色围裙，腰间插一块折得整齐的厨房布巾。",
        "personality": "说话简短、判断快，很少提高音量。生气时会安静地擦刀。对新人严格，但会把最难的步骤留给自己演示。",
        "background": "在城南经营一家只有十二个座位的小餐厅，已经做了二十三年。她记得每位常客不吃什么，也记得第一次开张那天的雨。",
        "notes": "示例人物卡。成熟角色的皱纹、烫痕与年龄感要保留，不要被模型“年轻化”。",
        "prompt_titles": ["主厨的第四十年"],
    },
    {
        "name": "沈阿婆",
        "people": ["女性老人"],
        "tags": ["七十八岁", "银发", "针线", "温柔", "窗光"],
        "favorite": False,
        "one_liner": "她缝补旧衣服，也缝补家里没人肯提起的那些年。",
        "appearance": "七十八岁，身量瘦小，背有些弯。银白头发在脑后松松挽成一个髻，老花镜总滑到鼻梁中段。脸上皱纹深，眼睛仍很亮，右手无名指有一圈戴戒指留下的浅痕。",
        "outfit": "米白色对襟棉布衫，外面套一件深棕色针织开衫，袖口磨得起球。手指上戴着顶针，围裙口袋里永远有一小卷红线。",
        "personality": "说话慢慢的，喜欢先看一会儿再开口。记性时好时坏，但记得家里每个人衣服的尺寸。不喜欢别人替她做决定。",
        "background": "住在老城区一栋带天井的旧房子里。年轻时做过裁缝，后来在街道工厂做质检。子女都在外地，她每天下午在窗边缝一点东西。",
        "notes": "示例人物卡。生成时不要磨皮，不要让她年轻化；银发髻、老花镜、顶针和红线是识别点。",
        "prompt_titles": ["外婆的针线篮", "秋日菜园的下午"],
    },
]


def seed_characters(config: Config, library) -> bool:
    """Add a small set of editable character cards once.

    This runs after the main library is loaded because prompts are matched by
    their human-readable titles rather than fragile hardcoded IDs.
    """
    marker = config.vault_dir / ".characters-seeded"
    if marker.exists():
        return False
    existing = list(config.characters_dir.glob("*.md"))
    if existing:
        marker.write_text("existing character cards\n", encoding="utf-8")
        return False

    prompts_by_title = {prompt.title: prompt for prompt in library.prompts.values()}
    base = datetime.now() - timedelta(days=16)
    for index, sample in enumerate(CHARACTER_SAMPLES, start=1):
        prompt_ids = []
        image_ids = []
        for title in sample.get("prompt_titles", []):
            prompt = prompts_by_title.get(title)
            if not prompt:
                continue
            if prompt.id not in prompt_ids:
                prompt_ids.append(prompt.id)
            for image_id in prompt.image_ids:
                if image_id not in image_ids:
                    image_ids.append(image_id)
        created = (base + timedelta(days=index)).isoformat(timespec="seconds")
        character = Character(
            id=f"c{index:04d}",
            seq=index,
            name=sample["name"],
            people=sample["people"],
            tags=sample["tags"],
            image_ids=image_ids,
            prompt_ids=prompt_ids,
            favorite=bool(sample.get("favorite")),
            one_liner=sample["one_liner"],
            appearance=sample["appearance"],
            outfit=sample["outfit"],
            personality=sample["personality"],
            background=sample["background"],
            notes=sample["notes"],
            created=created,
            updated=created,
        )
        character.path = f"{index:04d}-{safe_slug(character.name, 'character', 48)}.md"
        atomic_write_text(config.characters_dir / character.path, serialize_character(character))
    marker.write_text("seeded 2026\n", encoding="utf-8")
    return True
