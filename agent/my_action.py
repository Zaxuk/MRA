# -*- coding: utf-8 -*-
import json
import os
import re
import time
from maa.agent.agent_server import AgentServer
from maa.custom_action import CustomAction
from maa.context import Context
import enhance_state as st
from logger import logger
# 泡澡结束后要返回的决战出征节点，由各泡澡入口写入
_泡澡返回节点 = ""
# 考文垂编队结束后要返回的节点
_考文垂返回节点 = ""
# 当前决战队伍里的潜艇数量，满 6 只前不买经验
# 来源标记：unknown=未知，ocr=编队界面实测，cached=磁盘缓存，estimated=招募后粗算
# 只有 ocr/cached 来源的数量才能判定“已满”，估算值不能参与终态判断
_决战潜艇数 = 0
_决战潜艇已满 = False
_潜艇数来源 = "unknown"
# 考文垂开局阶段：""=A点，"B"=B点待离队，"B_done"=B点已离队，"C"=C点，"D"=D点之后
_考文垂阶段 = ""
# E6-1 第一关内已经打完的战斗数，用于 A/B/C 切阶段
_决战E61战斗数 = 0
# 当前战斗的阶段是否已经切换过；A 点初始为 True，战斗结果点继续时重置
_考文垂E61已切 = True
# 当前阶段（B/C/D）在编队里已经添加过的舰船数，以及本阶段是否已无船可加
_阶段已添加 = 0
_阶段无船 = False
# 当前阶段是否已经招募过 4 费潜艇，避免同一阶段重复招募
_阶段已招募 = False
# 当前前进点是否为地图上的“奖励”节点，仅奖励点结束后追击
_当前奖励点 = False
# 第二关开局是否已经用过紫貂技能
_第二关紫貂已用 = False
# 当前正在打第几关（1/2/3），用于区分各关的“点击继续”等节点
_当前关 = "1"
# 当前战斗是否为 BOSS 点
_当前BOSS点 = False
# 副官当前等级：<9 级时点数买经验，>=9 级时点数用来招募潜艇
_副官等级 = 1
# 第一关招募结束后继续走的决策流程（跳过招募节点，避免重复招募）
_考文垂后续流程 = [
    "决战进入编队界面",
    "决战识别boss点",
    "决战检测紫貂技能",
    "决战检测经验将满",
    "决战进入编队",
]
# 决战修理策略（由任务开始时的设置节点写入）
_决战修理阈值 = "大破"
_决战修理模式 = "repair"
_决战修理选择范围 = "大破"
_决战使用泡澡 = False
# 泡澡剩余时间超过该分钟数时改用快速修理（0=关闭，全部泡澡）
_泡澡超时快修分钟 = 0
# 任务选项「决战船舱满自动拆船（危险功能）」是否开启，由 set_dismantle_option 写入
_决战自动拆船 = False
# 潜艇数持久化：agent 重启后内存变量会重置，这里落盘避免丢失
_状态文件 = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".coventry_state.json")
def _保存状态():
    try:
        with open(_状态文件, "w", encoding="utf-8") as f:
            json.dump(
                {
                    "潜艇数": _决战潜艇数,
                    "潜艇已满": _决战潜艇已满,
                    "来源": _潜艇数来源,
                },
                f,
            )
    except Exception:
        pass
def _加载状态():
    global _决战潜艇数, _决战潜艇已满, _潜艇数来源
    try:
        with open(_状态文件, "r", encoding="utf-8") as f:
            d = json.load(f)
        数量 = max(0, min(6, int(d.get("潜艇数", 0))))
        来源 = str(d.get("来源", ""))
        if 数量 <= 0:
            _决战潜艇数 = 0
            _潜艇数来源 = "unknown"
        else:
            _决战潜艇数 = 数量
            # 磁盘上的实测值按 cached 处理；估算值保持 estimated，不能洗成可信来源
            _潜艇数来源 = (
                "cached" if 来源 == "ocr" else (来源 if 来源 in ("cached", "estimated") else "unknown")
            )
        # 只有实测/缓存值才能判定已满，估算值和未知来源不得参与“已满”判断
        _决战潜艇已满 = _潜艇数来源 in ("ocr", "cached") and _决战潜艇数 >= 6
    except Exception:
        pass
def _设置潜艇数(数量, 来源):
    """潜艇数量的唯一写入口：同时记录来源，估算值不允许把编队标成“已满”。"""
    global _决战潜艇数, _决战潜艇已满, _潜艇数来源
    _决战潜艇数 = max(0, min(6, int(数量)))
    _潜艇数来源 = 来源
    _决战潜艇已满 = 来源 in ("ocr", "cached") and _决战潜艇数 >= 6
    _保存状态()
    logger.info(
        f"潜艇状态：{_决战潜艇数} 只（来源 {来源}），{'已满6只' if _决战潜艇已满 else '未满6只'}"
    )
def _重置状态():
    global _决战潜艇数, _决战潜艇已满, _潜艇数来源
    _决战潜艇数 = 0
    _决战潜艇已满 = False
    _潜艇数来源 = "unknown"
    _保存状态()
_加载状态()

def _安全动作(cls):
    """给自定义动作加异常兜底：异常打印完整 traceback，避免被 ctypes 回调吞掉后“静默失败”。
    出错时返回 True 让流程继续走下去，而不是把整个任务判死。
    """
    原run = cls.run

    def run(self, context, argv):
        try:
            return 原run(self, context, argv)
        except Exception:
            import traceback
            logger.error(f"动作 {cls.__name__} 执行异常：\n{traceback.format_exc()}")
            return True

    cls.run = run
    return cls
def _取param(argv) -> dict:
    """兼容 argv.param / custom_action_param 为 dict 或 JSON 字符串的情况。"""
    for 值 in (getattr(argv, "param", None), getattr(argv, "custom_action_param", None)):
        if isinstance(值, dict):
            return 值
        if isinstance(值, str) and 值:
            try:
                return json.loads(值)
            except json.JSONDecodeError:
                continue
    return {}
def _当前画面(context):
    """DirectHit 节点没有自带截图，这里主动截一张，避免用到上一界面的缓存图。"""
    try:
        return context.tasker.controller.post_screencap().wait().get()
    except Exception:
        return context.tasker.controller.cached_image
def 取识别detail(reco) -> dict:
    """把自定义识别的 best_result.detail 统一解析成 dict，兼容多层 JSON 字符串。"""
    if not reco or not reco.hit or reco.best_result is None:
        return {}
    d = reco.best_result.detail
    for _ in range(3):
        if isinstance(d, dict):
            return d
        if isinstance(d, str) and d:
            d = json.loads(d)
        else:
            break
    return d if isinstance(d, dict) else {}
def _识别数字(context, node, image=None):
    """在指定 OCR 节点上抓取第一个数字；不依赖 expected 过滤，避免小数点/低对比漏识别。"""
    reco = context.run_recognition(node, image if image is not None else _当前画面(context))
    if not reco:
        return None
    texts = []
    best = getattr(reco, "best_result", None)
    if best is not None:
        texts.append(str(getattr(best, "text", "")))
    for r in list(getattr(reco, "filtered_results", None) or []) + list(getattr(reco, "all_results", None) or []):
        texts.append(str(getattr(r, "text", "")))
    for t in texts:
        m = re.search(r"\d+", t)
        if m:
            return int(m.group())
    return None
def _读取点数(context, image=None):
    return _识别数字(context, "考文垂点数数值", image)
def _读取战备点数(context, image=None):
    return _识别数字(context, "考文垂战备点数", image)
def _提亮图片(image):
    """战备舰队获取弹窗会把左下角等级压暗：先提亮，再按等级区域做直方图均衡。"""
    try:
        import numpy as np
        arr = np.asarray(image)
        if arr.ndim == 3:
            gray = arr[..., 0] * 0.114 + arr[..., 1] * 0.587 + arr[..., 2] * 0.299
        else:
            gray = arr.astype(np.float32)
        gray = (np.power(np.clip(gray, 0, 255) / 255.0, 0.40) * 255.0)
        # 等级文字区域（[18,578,120,50]）用来统计直方图
        roi = gray[578:628, 18:138]
        hist, _ = np.histogram(roi, bins=256, range=(0, 256))
        cdf = hist.cumsum().astype(np.float64)
        cdf /= max(1.0, float(cdf[-1]))
        eq = np.interp(gray, np.arange(256), cdf * 255).clip(0, 255).astype(np.uint8)
        if arr.ndim == 3:
            return np.stack([eq, eq, eq], axis=-1)
        return eq
    except Exception:
        return image
def _解析副官等级(reco):
    if not reco:
        return None
    texts = []
    best = getattr(reco, "best_result", None)
    if best is not None:
        texts.append(str(getattr(best, "text", "")))
    for r in list(getattr(reco, "filtered_results", None) or []) + list(getattr(reco, "all_results", None) or []):
        texts.append(str(getattr(r, "text", "")))
    for t in texts:
        m = re.search(r"[Ll]v\.?\s*(\d+)", t)
        if m:
            return int(m.group(1))
    return None
def _读取副官等级(context, image=None):
    """读取左下角副官等级，形如 Lv.5(3/15)，返回 5；压暗时自动提亮重试。"""
    image = image if image is not None else _当前画面(context)
    等级 = _解析副官等级(context.run_recognition("考文垂副官等级", image))
    if 等级 is None:
        等级 = _解析副官等级(context.run_recognition("考文垂副官等级", _提亮图片(image)))
    return 等级
# ========== 动作0：任务开始时重置记忆 ==========
@AgentServer.custom_action("reset_enhance_state")
@_安全动作
class ResetEnhanceState(CustomAction):
    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        st.重置()
        return True
# ========== 动作1：读素材数值后做决定 ==========
@AgentServer.custom_action("judge_material")
@_安全动作
class JudgeMaterial(CustomAction):
    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        reco = context.run_recognition(
            "读素材数值并判断",
            context.tasker.controller.cached_image,
        )
        数值 = 取识别detail(reco)
        # 强化前：能强化但自动选择后数值=0 → 该属性素材耗尽（只播报新增的）
        新耗尽 = [
            a for a in st.当前船可强化属性
            if 数值.get(a, 0) == 0 and a not in st.已耗尽属性
        ]
        st.已耗尽属性.update(新耗尽)
        for 属性名 in 新耗尽:
            logger.info(f"{属性名}属性素材已耗尽")
        if set(st.属性列表) <= st.已耗尽属性:
            context.override_next(argv.node_name, ["返回选船界面3"])
            return True
        这船还能强化 = any(
            a not in st.已耗尽属性 and 数值.get(a, 0) > 0
            for a in st.当前船可强化属性
        )
        if 这船还能强化:
            context.override_next(argv.node_name, ["点确定进强化确认"])
        else:
            context.override_next(argv.node_name, ["返回选船界面2"])
        return True
# ========== 动作2：读强化确认结果后做决定 + 日志播报 ==========
@AgentServer.custom_action("judge_enhance_result")
@_安全动作
class JudgeEnhanceResult(CustomAction):
    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        reco = context.run_recognition(
            "读强化结果并判断",
            context.tasker.controller.cached_image,
        )
        结果 = 取识别detail(reco)
        # 能强化但强化后仍非 MAX（含 OCR 漏读）→ 该素材不足以顶满，判定耗尽
        未满属性 = [a for a in st.当前船可强化属性 if 结果.get(a) != "MAX"]
        新耗尽 = [a for a in 未满属性 if a not in st.已耗尽属性]
        st.已耗尽属性.update(未满属性)
        for 属性名 in 新耗尽:
            logger.info(f"{属性名}属性素材已耗尽")
        强化满 = bool(st.当前船可强化属性) and not 未满属性
        提示 = f"{st.当前船名}：{'可强化属性已强化满' if 强化满 else '可强化属性未强化满'}"
        logger.info(提示)
        return True
# ========== 动作3：技能升级完成后的日志播报（含技能等级） ==========
@AgentServer.custom_action("report_upgrade_done")
@_安全动作
class ReportUpgradeDone(CustomAction):
    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        reco = context.run_recognition(
            "技能升级完成播报",
            context.tasker.controller.cached_image,
        )
        等级 = 取识别detail(reco).get("技能等级", "未识别")
        logger.info(f"{st.当前船名}：技能升级完成（当前等级 {等级}）")
        return True
# ========== 动作4：重置hit次数 ==========
@AgentServer.custom_action("clear_node_hit")
@_安全动作
class ClearNodeHit(CustomAction):
    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        # 1. 读取 custom_action_param（JSON 字符串）
        param_str = argv.custom_action_param
        
        # 2. 解析为字典；若为空则视为空字典
        if param_str:
            try:
                param = json.loads(param_str)
            except json.JSONDecodeError:
                return True
        else:
            param = {}
        
        target_node = param.get("target_node")
        if not target_node:
            return True
        
        # 3. 重置 hit 计数
        success = context.clear_hit_count(target_node)
        
        return True
# ========== 动作5：累加 dynamic_ocr 识别到的数值并输出到 UI ==========
@AgentServer.custom_action("accumulate_value")
@_安全动作
class AccumulateValue(CustomAction):
    """
    读取指定识别节点的 detail.values，按需过滤后累加，输出到 UI。

    custom_action_param:
    {
        "reco_node": "读掉落物",         # 必填，要调用的识别节点名（该节点用 dynamic_ocr）
        "mode": "each",                  # "each" 每个 key 单独累加；"sum" 所有 key 相加成一个总和
        "reset": false,                  # true 时先清零再累加
        "prefix": "累计",                # 输出前缀
        "only_keys": ["A_数量", "C_数量"] # 可选，只累加这些 key（精确匹配）；不传则累加全部
    }
    """

    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        param = argv.param or {}
        reco_node = param.get("reco_node")
        mode = param.get("mode", "each")
        reset = param.get("reset", False)
        prefix = param.get("prefix", "累计")
        only_keys = param.get("only_keys")

        if not reco_node:
            logger.error("[AccumulateValue] 请在 custom_action_param 中指定 'reco_node'")
            return True

        if reset:
            st.重置累加()
            logger.info(f"{prefix}：已清零")

        reco = context.run_recognition(
            reco_node,
            context.tasker.controller.cached_image,
        )
        detail = 取识别detail(reco)
        values = detail.get("values", {}) if isinstance(detail, dict) else {}

        if not values:
            logger.warning(f"{prefix}：本次没有可累加的数值（节点 {reco_node}）")
            return True

        # 按 key 名精确过滤
        if only_keys:
            允许 = set(only_keys)
            values = {k: v for k, v in values.items() if k in 允许}

        if not values:
            logger.warning(f"{prefix}：没有匹配的数值")
            return True

        if mode == "sum":
            total = sum(values.values())
            st.累加("总和", total)
            logger.info(f"{prefix}总和：{st.累加值['总和']}")
        else:
            for key, val in values.items():
                st.累加(key, val)
                logger.info(f"{prefix} {key}：{st.累加值[key]}")

        return True
# ========== 动作6：记录泡澡结束后要返回的决战出征节点 ==========
@AgentServer.custom_action("set_bath_resume")
@_安全动作
class SetBathResume(CustomAction):
    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        global _泡澡返回节点
        param = _取param(argv)
        _泡澡返回节点 = str(param.get("resume", "") or "")
        logger.info(f"检测到中破/大破，前往浴场；泡澡后返回：{_泡澡返回节点 or '未指定'}")
        return True
# ========== 动作7：泡澡结束后回到对应出征节点 ==========
@AgentServer.custom_action("resume_bath")
@_安全动作
class ResumeBath(CustomAction):
    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        global _泡澡返回节点
        image = _当前画面(context)
        # 仍停在浴场（还有船在泡）时不能判完成，先退出浴场继续等待
        texts = _全屏文字(context, image)
        if any(("号浴场" in t) or ("选择舰船" in t) for t, _b in texts):
            logger.info("泡澡完成判定：当前仍在浴场，点击返回并继续等待")
            context.tasker.controller.post_click(50, 37).wait()
            time.sleep(1.2)
            context.override_next(argv.node_name, ["决战泡澡刷新编队"])
            return True
        # 泡澡结束后再确认一次破损，避免修理位满时漏掉新的大破船
        still = bool(_颜色识别框(context.run_recognition("决战大破颜色", image)))
        if not still and _决战修理选择范围 == "中破大破":
            still = bool(_颜色识别框(context.run_recognition("决战中破颜色", image)))
        if still:
            logger.info("泡澡完成，仍有破损舰船，重新前往浴场")
            context.override_next(argv.node_name, ["决战泡澡入口1"])
            return True
        if _泡澡返回节点:
            logger.info(f"泡澡完成，返回决战出征：{_泡澡返回节点}")
            context.override_next(argv.node_name, [_泡澡返回节点])
        else:
            logger.warning("泡澡完成，但未记录返回节点")
        return True
# ========== 动作12：刷新编队界面状态（界面停留时不会自动刷新） ==========
@AgentServer.custom_action("refresh_formation")
@_安全动作
class RefreshFormation(CustomAction):
    """退出编队界面再重新进入，强制刷新血条/修理中状态。"""
    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        image = _当前画面(context)
        exit_box = _识别框(context.run_recognition("决战退出编队", image))
        if exit_box:
            _点击框(context, exit_box)
            logger.info("决战泡澡：退出编队界面，准备重新进入以刷新状态")
            time.sleep(1.2)
        else:
            logger.info("决战泡澡：未找到编队退出按钮，直接尝试重新进入")
        image = _当前画面(context)
        form_box = _识别框(context.run_recognition("决战检查编队", image))
        if form_box:
            _点击框(context, form_box)
            logger.info("决战泡澡：已重新进入编队界面")
            time.sleep(1.5)
        else:
            logger.warning("决战泡澡：未找到编队按钮，沿用当前界面")
        return True
# ========== 动作8：任务开始时写入决战修理策略 ==========
@AgentServer.custom_action("set_repair_strategy")
@_安全动作
class SetRepairStrategy(CustomAction):
    """
    custom_action_param:
    {
        "threshold": "大破" | "中破大破",
        "mode": "repair" | "terminate",
        "select": "大破" | "中破大破"
    }
    select 决定入浴时选择大破还是中破+大破。
    """
    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        global _决战修理阈值, _决战修理模式, _决战修理选择范围
        param = _取param(argv)
        _决战修理阈值 = str(param.get("threshold", "大破"))
        _决战修理模式 = str(param.get("mode", "repair"))
        _决战修理选择范围 = str(param.get("select", "大破"))
        logger.info(f"决战修理策略：阈值={_决战修理阈值}，模式={_决战修理模式}，选择范围={_决战修理选择范围}")
        return True
# ========== 动作8.1：任务开始时写入「船舱满自动拆船」开关 ==========
@AgentServer.custom_action("set_dismantle_option")
@_安全动作
class SetDismantleOption(CustomAction):
    """custom_action_param: { "value": "{决战船舱满自动拆船（危险功能）}" }"""
    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        global _决战自动拆船
        值 = str(_取param(argv).get("value", "")).strip()
        _决战自动拆船 = 值 in ("Yes", "yes", "YES", "是", "开启", "true", "True")
        logger.info(f"船舱满策略：自动拆船={'开启' if _决战自动拆船 else '关闭'}（选项值 {值}）")
        return True
# ========== 动作9：任务开始时写入决战修理方式（快修/泡澡） ==========
@AgentServer.custom_action("set_repair_mode")
@_安全动作
class SetRepairMode(CustomAction):
    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        global _决战使用泡澡
        param = _取param(argv)
        _决战使用泡澡 = bool(param.get("bath", False))
        logger.info(f"决战修理方式：{'自动泡澡' if _决战使用泡澡 else '快速修理'}")
        return True
# ========== 动作：设置泡澡超时改快速修理阈值（分钟，0=关闭） ==========
@AgentServer.custom_action("set_bath_quick_repair")
@_安全动作
class SetBathQuickRepair(CustomAction):
    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        global _泡澡超时快修分钟
        param = _取param(argv)
        try:
            分钟 = int(str(param.get("minutes", 0)).strip() or 0)
        except Exception:
            分钟 = 0
        _泡澡超时快修分钟 = max(0, 分钟)
        if _泡澡超时快修分钟 > 0:
            logger.info(f"泡澡超时快修：浴场内剩余时间超过 {_泡澡超时快修分钟} 分钟的潜艇改用快速修理")
        else:
            logger.info("泡澡超时快修：关闭（全部泡澡）")
        return True
# ========== 动作10：在编队界面判断破损等级并分流 ==========
@AgentServer.custom_action("judge_decision")
@_安全动作
class JudgeDecision(CustomAction):
    """
    custom_action_param:
    {
        "quick_node": "快速修理节点",
        "bath_node": "泡澡入口节点",
        "continue_node": "继续出征节点",
        "terminate_node": "终止战斗节点"
    }
    """
    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        param = _取param(argv)
        image = _当前画面(context)
        # 船还在泡澡/修理中时游戏不允许出征（点击开始出征后界面不动，直到 120s 超时报错）。
        # 进浴场读船头上的倒计时，按剩余时间动态等待；等待交给流程节点，避免阻塞 agent。
        修理中 = context.run_recognition("决战泡澡检查修理中", image)
        if 修理中 and 修理中.hit:
            剩余, 已搓 = _读取浴场剩余秒数(context)
            if 已搓:
                logger.info(f"决战编队：等待修理时自动搓澡 {已搓} 艘")
            if 剩余 is not None:
                if 剩余 <= 0:
                    等待秒 = 2
                    说明 = "浴场已无剩余修理倒计时"
                else:
                    等待秒 = min(max(剩余 + 3, 10), 600)
                    说明 = f"剩余约 {剩余} 秒"
            else:
                等待秒 = 60
                说明 = "未读到剩余时间"
            logger.info(f"决战编队：检测到「修理中」舰船（{说明}），{等待秒} 秒后复查")
            if not context.override_pipeline(
                {"考文垂等待修理": {"post_delay": int(等待秒 * 1000)}}
            ):
                logger.warning("决战编队：写入等待间隔失败，将按节点默认 60 秒复查")
            context.override_next("考文垂等待修理", [argv.node_name])
            context.override_next(argv.node_name, ["考文垂等待修理"])
            return True
        # 这里一定在编队界面，顺手刷新一次编队潜艇数：
        # 之前的统计只在进入编队时跑一次，之后在“地图/招募页”读不到，数量会一直停在旧值
        潜艇卡框, 原始标签数 = _读取潜艇卡片框(context, image)
        if 潜艇卡框 is None:
            logger.warning("决战编队：未能统计潜艇（当前界面不在编队卡片区），保留原值")
        elif 潜艇卡框:
            数量 = len(潜艇卡框)
            _设置潜艇数(数量, "ocr")
            logger.info(f"决战编队：潜艇标签 {原始标签数} 个，按位置去重后 {数量} 只")
        大破 = context.run_recognition("决战大破颜色", image)
        中破 = context.run_recognition("决战中破颜色", image)
        有大破 = bool(大破 and 大破.hit)
        有中破 = bool(中破 and 中破.hit)
        命中 = 有大破 if _决战修理阈值 == "大破" else (有大破 or 有中破)
        # 智能修理：编队里一半及以上潜艇受损，或任意一艘潜艇大破，直接修理
        大破框 = _颜色识别框(大破)
        中破框 = _颜色识别框(中破)
        潜艇总数 = len(潜艇卡框) if 潜艇卡框 else 0
        受损潜艇数 = _数受损潜艇(潜艇卡框 or [], 大破框 + 中破框)
        大破潜艇数 = _数受损潜艇(潜艇卡框 or [], 大破框)
        半数受损 = 潜艇总数 > 0 and 受损潜艇数 * 2 >= 潜艇总数
        if 潜艇总数:
            logger.info(
                f"决战编队：受损潜艇 {受损潜艇数}/{潜艇总数} 艘"
                f"（其中大破潜艇 {大破潜艇数} 艘），"
                f"{'达到一半及以上' if 半数受损 else '未到一半'}"
            )
        状态 = []
        if 有大破:
            状态.append("大破")
        if 有中破:
            状态.append("中破")
        状态文字 = "、".join(状态) if 状态 else "无破损"
        智能修理 = _决战修理模式 == "smart"
        if 智能修理:
            需要智能修理 = 半数受损 or 大破潜艇数 > 0
            if 需要智能修理:
                if 半数受损 and 大破潜艇数 > 0:
                    原因 = f"达到一半及以上（含大破潜艇 {大破潜艇数} 艘）"
                elif 大破潜艇数 > 0:
                    原因 = f"存在大破潜艇 {大破潜艇数} 艘"
                else:
                    原因 = "达到一半及以上"
                if _决战使用泡澡:
                    target = param.get("bath_node")
                    logger.info(
                        f"决战编队：{原因}，智能修理：按配置前往浴场泡澡"
                        "（修理全部中破/大破潜艇），修好后继续"
                    )
                else:
                    target = param.get("quick_node")
                    logger.info(
                        f"决战编队：{原因}，智能修理：按配置快速修理"
                        "（修理全部中破/大破潜艇），修好后继续"
                    )
            else:
                target = param.get("continue_node")
                if 潜艇总数 == 0:
                    logger.info("决战编队：未能确认受损潜艇数量，智能修理不触发，继续出征")
                else:
                    logger.info(
                        f"决战编队：受损潜艇 {受损潜艇数}/{潜艇总数} 艘，"
                        "未到一半且无大破潜艇，智能修理不触发，继续出征"
                    )
        elif not 命中:
            target = param.get("continue_node")
            logger.info(f"决战编队：{状态文字}，未达到修理阈值，继续出征")
        elif _决战修理模式 == "terminate":
            target = param.get("terminate_node", "决战终止战斗")
            logger.info(f"决战编队：{状态文字}，按设置终止战斗")
        elif _决战使用泡澡:
            target = param.get("bath_node")
            logger.info(f"决战编队：{状态文字}，前往浴场泡澡")
        else:
            target = param.get("quick_node")
            logger.info(f"决战编队：{状态文字}，快速修理")
        if not target:
            logger.warning("judge_decision 未指定目标节点")
            return True
        context.override_next(argv.node_name, [target])
        return True
def _颜色识别框(reco) -> list:
    """收集 ColorMatch 所有匹配框，返回去重后的 (x, y, w, h) 列表。"""
    if not reco or not reco.hit:
        return []
    boxes = []
    for r in getattr(reco, "all_results", None) or []:
        b = getattr(r, "box", None)
        if b and len(b) == 4:
            boxes.append(tuple(int(v) for v in b))
    if not boxes:
        b = getattr(reco, "box", None)
        if b and len(b) == 4:
            boxes.append(tuple(int(v) for v in b))
    return list(dict.fromkeys(boxes))
def _浴场倒计时秒数(context, texts) -> list:
    结果 = []
    for t, _b in texts:
        m = re.search(r"(\d{1,2}):(\d{2}):(\d{2})", t)
        if not m:
            continue
        秒 = int(m.group(1)) * 3600 + int(m.group(2)) * 60 + int(m.group(3))
        if 秒 > 0:
            结果.append(秒)
    return 结果
def _读取浴场剩余秒数(context):
    """在出征准备/编队界面点「修理舰船」进浴场，先自动搓澡，再读倒计时后返回原界面。

    返回 (可见倒计时中的最小剩余秒数或 None, 本次自动搓澡艘数)。
    """
    image = _当前画面(context)
    box = _识别框(context.run_recognition("决战前往浴场", image))
    if not box:
        logger.info("决战编队：未找到「修理舰船」入口，无法读取剩余时间")
        return None, 0
    _点击框(context, box)
    time.sleep(1.5)
    image = _当前画面(context)
    texts = _全屏文字(context, image)
    if not any(("号浴场" in t) or ("选择舰船" in t) for t, _b in texts):
        logger.info("决战编队：未能进入浴场界面，无法读取剩余时间")
        return None, 0
    初始有计时 = bool(_泡澡计时框(context, image))
    已搓 = _搓完当前浴场(context, 首轮超时=15.0)
    剩余列表 = _浴场倒计时秒数(context, _全屏文字(context, _当前画面(context)))
    if _切换浴场(context, "2号浴场"):
        已搓 += _搓完当前浴场(context, 首轮超时=8.0)
        剩余列表 += _浴场倒计时秒数(context, _全屏文字(context, _当前画面(context)))
        if 剩余列表:
            初始有计时 = True
    # 点左上角返回，离开浴场
    for _ in range(3):
        context.tasker.controller.post_click(50, 37).wait()
        time.sleep(1.0)
        image = _当前画面(context)
        if not any(
            ("号浴场" in t) or ("选择舰船" in t)
            for t, _b in _全屏文字(context, image)
        ):
            break
    else:
        logger.warning("决战编队：读取修理时间后未能退出浴场")
    if not 剩余列表 and 初始有计时:
        # 进浴场时有倒计时、处理完（搓澡/超时快修）后全部消失：修理已完成，立即复查
        return 0, 已搓
    return (min(剩余列表) if 剩余列表 else None), 已搓
# ========== 动作11：按修理范围在“选择受损舰船”里逐艘点选入浴 ==========
@AgentServer.custom_action("click_bath_ships")
@_安全动作
class ClickBathShips(CustomAction):
    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        if _决战修理选择范围 == "中破大破":
            logger.info("决战泡澡：中破+大破模式，直接点击全部入浴")
            return True
        # 选船面板点一艘会立刻入浴并关闭面板，所以必须一艘一艘地来：
        # 开面板 → 选一艘 → 面板自动关闭 → 再开面板 → 选下一艘
        time.sleep(0.8)  # 等选择面板动画
        已入浴 = 0
        已试 = set()
        for _ in range(8):
            image = _当前画面(context)
            if not _浴场面板已打开(context, image):
                _打开浴场选船(context)
                time.sleep(1.2)
                image = _当前画面(context)
                if not _浴场面板已打开(context, image):
                    logger.warning("决战泡澡：选船面板未打开，停止选船")
                    break
            boxes = [b for b in _泡澡可选框(context, image) if b not in 已试]
            logger.info(f"决战泡澡：面板内可入浴候选 {len(boxes)} 个")
            if not boxes:
                break
            _点击框(context, boxes[0])
            time.sleep(1.2)
            image = _当前画面(context)
            if _浴场面板已打开(context, image):
                # 点不动（已在泡澡或修理位满），换下一个候选
                已试.add(boxes[0])
                continue
            已入浴 += 1
        logger.info(f"决战泡澡：已送入浴场 {已入浴} 艘大破/中破舰船")
        # 选船面板还开着就关掉，避免后续“全部入浴/满位检测”误匹配死循环
        if _浴场面板已打开(context, _当前画面(context)):
            context.tasker.controller.post_click(1219, 60).wait()
            logger.info("决战泡澡：关闭选船面板")
            time.sleep(0.8)
        return True
def _浴场面板已打开(context, image):
    if _识别框(context.run_recognition("决战浴场全部入浴", image)):
        return True
    return any("选择受损舰船" in t for t, _b in _全屏文字(context, image))
def _打开浴场选船(context):
    image = _当前画面(context)
    for t, b in _全屏文字(context, image):
        if "选择舰船" in t:
            _点击框(context, b)
            time.sleep(1.2)
            return
    # 找不到按钮就什么都不点，避免误点把面板关掉
    time.sleep(0.5)
def _泡澡可选框(context, image):
    """返回面板里的大破/中破舰船框（点击无效的由调用方记录跳过）。"""
    boxes = _颜色识别框(context.run_recognition("决战泡澡大破颜色", image))
    boxes += _颜色识别框(context.run_recognition("决战泡澡中破颜色", image))
    return list(dict.fromkeys(boxes))
# ========== 动作：自动搓澡（按箭头提示滑屏） ==========
@AgentServer.custom_action("scrub_bath_ships")
@_安全动作
class ScrubBathShips(CustomAction):
    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        已搓 = _搓完当前浴场(context)
        # 1号浴场满员时多余的船会被分到 2号浴场（3号带锁未解锁），切换过去一起搓
        for 名称 in ("2号浴场",):
            if _切换浴场(context, 名称):
                已搓 += _搓完当前浴场(context, 首轮超时=8.0)
        logger.info(f"决战泡澡：自动搓澡结束，共处理 {已搓} 艘")
        return True
def _搓完当前浴场(context, 首轮超时=40.0) -> int:
    已搓 = 0
    已搓点 = []
    for 轮 in range(6):
        if 轮 == 0:
            _image, 计时 = _等待泡澡计时(context, 超时秒=首轮超时)
            if 计时 and _泡澡超时快修分钟 > 0:
                快修数 = _快速修理超时泡澡船(context)
                if 快修数:
                    logger.info(f"决战泡澡：超时快速修理 {快修数} 艘，剩余泡澡船继续搓澡")
                    _img, 项 = _等待浴场计时(context, 超时秒=5.0)
                    计时 = [b for b, _秒 in 项]
                else:
                    计时 = sorted(
                        _泡澡计时框(context, _当前画面(context)),
                        key=lambda b: (b[1], b[0]),
                    )
        else:
            time.sleep(1.0)
            计时 = sorted(
                _泡澡计时框(context, _当前画面(context)),
                key=lambda b: (b[1], b[0]),
            )
        计时 = [b for b in 计时 if not _附近已搓(_计时点击点(b), 已搓点)]
        if not 计时 and 轮 > 0:
            # 刚入浴/刚换位置的船可能晚一点才出现，稍等再确认一次
            time.sleep(2.0)
            计时 = [
                b
                for b in sorted(
                    _泡澡计时框(context, _当前画面(context)),
                    key=lambda b: (b[1], b[0]),
                )
                if not _附近已搓(_计时点击点(b), 已搓点)
            ]
        logger.info(
            f"决战泡澡：第 {轮 + 1} 轮待搓计时 {len(计时)} 个 "
            f"{[(int(b[0]), int(b[1])) for b in 计时]}"
        )
        if not 计时:
            break
        本轮有进展 = False
        for b in 计时[:4]:
            cx, cy = _计时点击点(b)
            if not _点击计时后等箭头(context, cx, cy):
                continue
            完成 = _搓澡小游戏(context)
            logger.info(f"决战泡澡：搓澡{'成功' if 完成 else '未完成'}（第 {已搓 + 1} 艘）")
            if not 完成:
                continue
            已搓 += 1
            已搓点.append((cx, cy))
            本轮有进展 = True
            time.sleep(1.2)
        if not 本轮有进展:
            break
    return 已搓
def _切换浴场(context, 名称) -> bool:
    """点击指定的 N号浴场 标签，按顶部浴场标签区的画面变化判断是否切换成功。"""
    image0 = _当前画面(context)
    box = None
    for t, b in _全屏文字(context, image0):
        if 名称 in t:
            box = tuple(int(v) for v in b)
            break
    if not box:
        return False
    _点击框(context, box)
    time.sleep(2.0)
    image1 = _当前画面(context)
    try:
        import numpy as np
        a = np.asarray(image0)[100:345, 0:280].astype(np.int16)
        b = np.asarray(image1)[100:345, 0:280].astype(np.int16)
        变化比例 = float((np.abs(a - b).max(axis=2) > 15).mean())
    except Exception:
        变化比例 = 0.0
    if 变化比例 < 0.03:
        logger.info(f"决战泡澡：切换「{名称}」未生效或未解锁（标签区变化 {变化比例:.2f}）")
        return False
    logger.info(f"决战泡澡：已切换到「{名称}」（标签区变化 {变化比例:.2f}）")
    return True
def _泡澡计时项(context, image):
    """浴场里正在泡澡的船上方会显示 00:00:00 计时，返回 [(计时框, 剩余秒数)]。"""
    out = []
    for t, b in _全屏文字(context, image):
        m = re.search(r"(\d{1,2}):(\d{2}):(\d{2})", t)
        if not m or not b or len(b) != 4:
            continue
        秒 = int(m.group(1)) * 3600 + int(m.group(2)) * 60 + int(m.group(3))
        if 秒 > 0:
            out.append((tuple(int(v) for v in b), 秒))
    out.sort(key=lambda it: (it[0][1], it[0][0]))
    return out
def _泡澡计时框(context, image):
    """浴场里正在泡澡的计时 OCR 框列表。"""
    return [b for b, _秒 in _泡澡计时项(context, image)]
def _澡巾气泡坐标(timer_box):
    """由倒计时 OCR 框推算该船上方的澡巾气泡点击坐标。

    实测 2 艘/4 艘同屏时气泡都在计时文字右侧约 110px、上方约 20px；
    宽框（左侧乱码并入）按计时文字实际所在的右端定位。
    """
    x, y, w, h = [int(v) for v in timer_box]
    文字中心x = x + w - 45 if w > 140 else x + w / 2
    return int(文字中心x + 110), int(y + h / 2 - 20)
def _等待浴场计时(context, 超时秒=5.0, 间隔秒=0.4):
    """轮询等待浴场倒计时重新出现（快修/换船动画期间可能短暂读不到）。"""
    开始 = time.time()
    while True:
        image = _当前画面(context)
        项 = _泡澡计时项(context, image)
        if 项 or time.time() - 开始 >= 超时秒:
            return image, 项
        time.sleep(间隔秒)
def _快速修理确认框(context, image):
    """若当前显示浴场“快速修理”弹窗，返回“确认”按钮框；否则返回 None。"""
    texts = _全屏文字(context, image)
    if not any(("快速修理" in t) or ("使用快速修理工具" in t) for t, _b in texts):
        return None
    for t, b in texts:
        if "确认" in t.replace(" ", "") and 430 <= int(b[1]) <= 560:
            return tuple(int(v) for v in b)
    # 弹窗确认按钮固定位置兜底
    return (405, 473, 135, 46)
def _快速修理超时泡澡船(context) -> int:
    """把浴场里剩余时间超过阈值的潜艇逐艘点气泡→确认快速修理，返回成功艘数。"""
    if _泡澡超时快修分钟 <= 0:
        return 0
    阈值 = _泡澡超时快修分钟 * 60
    已试点 = []
    已快修 = 0
    for _ in range(6):
        项 = _泡澡计时项(context, _当前画面(context))
        if not 项 and 已快修:
            # 快修成功动画期间其他船倒计时可能短暂读不到，等它重新出现再判断
            _img, 项 = _等待浴场计时(context, 超时秒=5.0)
        超时项 = [
            (b, 秒)
            for b, 秒 in 项
            if 秒 > 阈值
            and not any(abs(b[0] - px) <= 60 and abs(b[1] - py) <= 40 for px, py in 已试点)
        ]
        if not 超时项:
            break
        box, 秒 = 超时项[0]
        已试点.append((box[0], box[1]))
        bx, by = _澡巾气泡坐标(box)
        logger.info(
            f"决战泡澡：超过阈值 {_泡澡超时快修分钟} 分钟（剩余 {秒 // 60} 分 {秒 % 60} 秒），"
            f"点击气泡({bx},{by})改用快速修理"
        )
        context.tasker.controller.post_click(bx, by).wait()
        time.sleep(0.8)
        image = _当前画面(context)
        确认框 = _快速修理确认框(context, image)
        if not 确认框:
            # 气泡点偏时在附近微调重试
            for dx, dy in ((-25, 0), (25, 0), (0, -20), (0, 20)):
                context.tasker.controller.post_click(bx + dx, by + dy).wait()
                time.sleep(0.6)
                image = _当前画面(context)
                确认框 = _快速修理确认框(context, image)
                if 确认框:
                    break
        if not 确认框:
            _保存调试图片(image, f"泡澡快修无弹窗_{time.strftime('%H%M%S')}.png")
            logger.warning(f"决战泡澡：点击气泡({bx},{by})后未出现快速修理弹窗，跳过该船")
            continue
        _点击框(context, 确认框)
        time.sleep(1.5)
        image = _当前画面(context)
        if _快速修理确认框(context, image):
            # 弹窗还在（如快速修理工具不足）：点取消关闭，改回泡澡
            for t, b in _全屏文字(context, image):
                if "取消" in t:
                    _点击框(context, tuple(int(v) for v in b))
                    break
            else:
                context.tasker.controller.post_click(778, 493).wait()
            logger.warning("决战泡澡：快速修理确认后弹窗仍在（可能快速修理工具不足），改回泡澡")
            time.sleep(0.5)
            continue
        已快修 += 1
        logger.info(f"决战泡澡：超时船已快速修理（共 {已快修} 艘）")
        time.sleep(0.8)
    return 已快修
def _计时点击点(box):
    """由倒计时 OCR 框算点船坐标。

    OCR 有时把左侧乱码并进文本，框会异常宽（如 256px）；计时文字在框右侧，
    宽框按右边缘定位，正常框按中心定位，避免点到船左边的空位。
    """
    x, y, w, h = [int(v) for v in box]
    cx = int(x + w - 45) if w > 140 else int(x + w / 2)
    cy = int(y + h + 60)
    return cx, cy
def _附近已搓(点击点, 已搓点列表) -> bool:
    for px, py in 已搓点列表:
        if abs(点击点[0] - px) <= 70 and abs(点击点[1] - py) <= 55:
            return True
    return False
def _等待泡澡计时(context, 超时秒=40.0, 间隔秒=2.0):
    """浴场入场/转场动画期间没有倒计时；轮询等待，返回 (画面, 计时框列表)。"""
    开始 = time.time()
    下次日志 = 0.0
    while True:
        image = _当前画面(context)
        计时 = sorted(_泡澡计时框(context, image), key=lambda b: (b[1], b[0]))
        if 计时:
            已等 = time.time() - 开始
            if 已等 >= 1.0:
                logger.info(f"决战泡澡：等待 {已等:.1f}s 后识别到 {len(计时)} 个倒计时")
            return image, 计时
        已等 = time.time() - 开始
        if 已等 >= 超时秒:
            _保存调试图片(image, f"搓澡无计时_{time.strftime('%H%M%S')}.png")
            logger.warning(
                f"决战泡澡：等待 {超时秒:.0f}s 仍无倒计时，"
                "已保存 debug/搓澡无计时_*.png"
            )
            return image, []
        if 已等 >= 下次日志:
            logger.info(f"决战泡澡：等待浴场倒计时出现（已等 {已等:.0f}s）")
            下次日志 = 已等 + 5.0
        time.sleep(间隔秒)
def _点击计时后等箭头(context, cx, cy) -> bool:
    context.tasker.controller.post_click(int(cx), int(cy)).wait()
    time.sleep(0.8)
    image = None
    for _ in range(5):
        image = _当前画面(context)
        if _检测搓澡箭头(image):
            return True
        time.sleep(0.5)
    _保存调试图片(image, f"搓澡入口_{time.strftime('%H%M%S')}.png")
    logger.warning(
        f"决战泡澡：点击计时({int(cx)},{int(cy)})后没有出现搓澡箭头，"
        "已保存 debug/搓澡入口_*.png"
    )
    return False
def _搓澡箭头连通域(mask):
    """纯 numpy 8 邻域连通域（agent 运行环境没有 cv2）。返回 [(ys, xs)]。"""
    import numpy as np
    H, W = mask.shape
    seen = np.zeros((H, W), dtype=bool)
    comps = []
    ys, xs = np.nonzero(mask)
    for y0, x0 in zip(ys.tolist(), xs.tolist()):
        if seen[y0, x0]:
            continue
        stack = [(y0, x0)]
        seen[y0, x0] = True
        py = []
        px = []
        while stack:
            y, x = stack.pop()
            py.append(y)
            px.append(x)
            for dy in (-1, 0, 1):
                ny = y + dy
                if ny < 0 or ny >= H:
                    continue
                for dx in (-1, 0, 1):
                    nx = x + dx
                    if nx < 0 or nx >= W:
                        continue
                    if mask[ny, nx] and not seen[ny, nx]:
                        seen[ny, nx] = True
                        stack.append((ny, nx))
        comps.append((py, px))
    return comps

def _检测搓澡箭头(image):
    """搓澡小游戏：返回尚未点亮的灰色箭头 [(中心x, 中心y, 方向)]，按 x 从左到右。

    未滑动的箭头是 69~72px、面积约 730 的灰色轮廓连通域（亮度约 60~85）；
    滑对后箭头点亮成橙/白色，连通域面积 2000+，被面积上限过滤掉；
    小游戏结束回到浴场后整块区域是亮色场景（连通域数万），同样返回空。
    """
    try:
        import numpy as np
        arr = np.asarray(image)
        if arr.ndim == 3:
            a = arr[..., :3].astype(np.float32)
            # MaaFramework 图像 numpy 通道顺序为 RGB
            gray = a[..., 0] * 0.299 + a[..., 1] * 0.587 + a[..., 2] * 0.114
        else:
            gray = arr.astype(np.float32)
        x0, y0, x1, y1 = 180, 395, 1280, 495
        band = gray[y0:y1, x0:x1]
        mask = band > 55
        out = []
        for py, px in _搓澡箭头连通域(mask):
            面积 = len(py)
            if 面积 < 550 or 面积 > 1000:
                continue
            ys = np.asarray(py)
            xs = np.asarray(px)
            ymin, ymax = int(ys.min()), int(ys.max())
            xmin, xmax = int(xs.min()), int(xs.max())
            w = xmax - xmin + 1
            h = ymax - ymin + 1
            if not (58 <= w <= 82 and 58 <= h <= 82):
                continue
            sub = np.zeros((h, w), dtype=np.float32)
            sub[ys - ymin, xs - xmin] = 1.0
            列跨度 = sub.sum(axis=0)  # 每列的高度（像素数）
            行跨度 = sub.sum(axis=1)  # 每行的宽度（像素数）
            中列 = int(列跨度[w // 3 : 2 * w // 3].max())
            中行 = int(行跨度[h // 3 : 2 * h // 3].max())
            if 中行 >= 中列:
                # 水平箭头：箭身在中间行；箭头头部所在侧的列跨度更大
                q = max(1, w // 3)
                左 = int(列跨度[:q].max())
                右 = int(列跨度[-q:].max())
                方向 = "左" if 左 >= 右 else "右"
            else:
                # 垂直箭头：箭身在中间列；箭头头部所在侧的行跨度更大
                p = max(1, h // 3)
                上 = int(行跨度[:p].max())
                下 = int(行跨度[-p:].max())
                方向 = "上" if 上 >= 下 else "下"
            out.append((x0 + xmin + w // 2, y0 + ymin + h // 2, 方向))
        out.sort()
        return out
    except Exception:
        return []
def _搓澡箭头已点亮(image, cx, cy) -> bool:
    """判断箭头槽位是否已被正确滑动点亮（未点亮时高亮像素为 0，点亮后 2000+）。"""
    try:
        import numpy as np
        arr = np.asarray(image)
        if arr.ndim == 3:
            mx = arr[..., :3].astype(np.int16).max(axis=2)
        else:
            mx = arr.astype(np.int16)
        x = max(0, int(cx) - 42)
        y = max(0, int(cy) - 45)
        crop = mx[y:y + 90, x:x + 84]
        return int((crop > 120).sum()) > 500
    except Exception:
        return False
def _搓背结果(context, image):
    """搓澡小游戏结算文案：返回 "成功" / "失败" / None。"""
    try:
        texts = _全屏文字(context, image)
        joined = "".join(str(t).replace(" ", "") for t, _b in texts)
        if "搓背成功" in joined or ("成功" in joined and "减少" in joined):
            return "成功"
        if "搓背失败" in joined or ("失败" in joined and "搓背" in joined):
            return "失败"
    except Exception:
        pass
    return None
def _搓澡小游戏(context):
    """按从左到右顺序滑动箭头：滑对会点亮，必须点亮当前箭头后再滑下一个。

    旧逻辑用「已滑过位置」去重，方向识别错导致滑动未被接受后不再重试该位置，
    只能刷「当前 N 个箭头均已滑过」直到 17 秒超时「搓背失败！」。
    现在每滑一次都检查槽位是否点亮，未点亮会重新识别方向并重试；
    最后一滑后游戏会直接切「搓背成功！」遮罩，此时槽位高亮检查可能来不及为真，
    因此同时识别结算文案与「全部槽位都滑过且无未点亮箭头」来判定成功。
    """
    开始 = time.time()
    image = _当前画面(context)
    首次箭头 = _检测搓澡箭头(image)
    if not 首次箭头:
        _保存调试图片(image, f"搓澡_{time.strftime('%H%M%S')}.png")
        logger.warning("决战泡澡：未检测到搓澡箭头，已保存 debug/搓澡_*.png 供核对")
        return False
    _保存调试图片(image, f"搓澡箭头_{time.strftime('%H%M%S')}.png")
    logger.info(
        f"决战泡澡：检测到搓澡箭头 {len(首次箭头)} 个 "
        f"{[(x, d) for x, y, d in 首次箭头]}"
    )
    总 = len(首次箭头)
    已点 = 0
    失败次数 = {}
    while time.time() - 开始 < 15.0:
        image = _当前画面(context)
        结果 = _搓背结果(context, image)
        if 结果 == "成功":
            _保存调试图片(image, f"搓澡完成_{time.strftime('%H%M%S')}.png")
            logger.info(
                f"决战泡澡：小游戏结算「搓背成功」（已点亮 {已点}/{总}，"
                f"已尝试槽位 {len(失败次数)}/{总}）"
            )
            return True
        if 结果 == "失败":
            _保存调试图片(image, f"搓澡失败_{time.strftime('%H%M%S')}.png")
            logger.warning("决战泡澡：小游戏结算「搓背失败」")
            context.tasker.controller.post_click(1157, 670).wait()
            time.sleep(0.8)
            return False
        待滑 = _检测搓澡箭头(image)
        if not 待滑:
            if 已点 >= 总 or len(失败次数) >= 总:
                # 最后一滑后的亮暗判定可能被结算遮罩抢先，再确认一帧无未点亮箭头即成功
                time.sleep(0.3)
                if not _检测搓澡箭头(_当前画面(context)):
                    _保存调试图片(image, f"搓澡完成_{time.strftime('%H%M%S')}.png")
                    logger.info(
                        f"决战泡澡：搓澡箭头已全部滑完且无未点亮箭头（{已点}/{总} 个）"
                    )
                    return True
            # 滑动后的转场动画/短暂遮挡帧：稍等再确认
            time.sleep(0.3)
            continue
        ax, ay, 方向 = 待滑[0]  # 最左边还没点亮的箭头
        槽 = min(range(总), key=lambda i: abs(首次箭头[i][0] - ax))
        次数 = 失败次数.get(槽, 0) + 1
        失败次数[槽] = 次数
        if 次数 > 4:
            logger.warning(f"决战泡澡：第 {槽 + 1} 个箭头({ax},{ay}) 连续 {次数 - 1} 次未点亮，放弃本轮")
            break
        logger.info(
            f"决战泡澡：滑动第 {已点 + 1}/{总} 个箭头 ({ax},{ay}) 方向 {方向}"
            f"（第 {次数} 次尝试）"
        )
        dx, dy = {"左": (-170, 0), "右": (170, 0), "上": (0, -150), "下": (0, 150)}[方向]
        # 按箭头自身位置滑，不能用固定坐标：箭头分布在 x=250~1030
        context.tasker.controller.post_swipe(int(ax), int(ay), int(ax + dx), int(ay + dy), 260).wait()
        time.sleep(0.45)
        after = _当前画面(context)
        if _搓背结果(context, after) == "成功":
            _保存调试图片(after, f"搓澡完成_{time.strftime('%H%M%S')}.png")
            logger.info(f"决战泡澡：小游戏结算「搓背成功」（第 {已点 + 1}/{总} 滑后）")
            return True
        if _搓澡箭头已点亮(after, ax, ay):
            已点 += 1
            logger.info(f"决战泡澡：箭头({ax},{ay}) 已点亮（{已点}/{总}）")
        else:
            logger.info(f"决战泡澡：箭头({ax},{ay}) 方向 {方向} 滑动后未点亮，重新识别后重试")
            time.sleep(0.25)
    image = _当前画面(context)
    _保存调试图片(image, f"搓澡未完成_{time.strftime('%H%M%S')}.png")
    logger.warning(
        f"决战泡澡：搓澡未完成（已点亮 {已点}/{总} 个箭头），"
        "已保存 debug/搓澡未完成_*.png"
    )
    context.tasker.controller.post_click(1157, 670).wait()
    time.sleep(0.8)
    return False
def _点击框(context, box):
    """点击识别框中心。"""
    x, y, w, h = box
    context.tasker.controller.post_click(int(x + w / 2), int(y + h / 2)).wait()
    time.sleep(0.2)
def _关闭招募页(context, image):
    """若当前停在战备舰队获取页，点击“关闭”退出。"""
    texts = _全屏文字(context, image)
    for t, b in texts:
        if "关闭" in t:
            _点击框(context, b)
            logger.info("考文垂招募：点击关闭，退出战备舰队获取")
            time.sleep(1.0)
            return True
    if any("战备舰队获取" in t for t, _b in texts):
        context.tasker.controller.post_click(775, 681).wait()
        logger.info("考文垂招募：未识别到关闭文字，点击固定坐标退出招募")
        time.sleep(1.0)
        return True
    return False
def _识别框(reco):
    """取识别结果的最佳框。"""
    if not reco or not reco.hit:
        return None
    best = getattr(reco, "best_result", None)
    box = getattr(best, "box", None) if best is not None else None
    if box is None:
        box = getattr(reco, "box", None)
    return tuple(int(v) for v in box) if box and len(box) == 4 else None
def _全屏文字(context, image):
    """全屏 OCR，返回 [(文字, 识别框), ...]。"""
    reco = context.run_recognition("决战开局全屏OCR", image)
    out = []
    seen = set()
    if reco and reco.hit:
        results = list(getattr(reco, "all_results", None) or []) + list(
            getattr(reco, "filtered_results", None) or []
        )
        for r in results:
            t = getattr(r, "text", "")
            b = getattr(r, "box", None)
            if t and b and len(b) == 4:
                key = (str(t), tuple(int(v) for v in b))
                if key not in seen:
                    seen.add(key)
                    out.append(key)
        if not out:
            best = getattr(reco, "best_result", None)
            if best is not None:
                t = getattr(best, "text", "")
                b = getattr(best, "box", None)
                if t and b and len(b) == 4:
                    out.append((str(t), tuple(int(v) for v in b)))
    return out
# 战备舰队获取四张卡的横向中心 → 对应卡牌左上角 +1/+2/+3 标记的检测区域
_重复标记框 = (
    (321, [244, 172, 48, 35]),
    (481, [405, 172, 46, 33]),
    (641, [567, 174, 48, 35]),
    (802, [726, 173, 45, 32]),
)
def _是重复潜艇卡(context, image, box) -> bool:
    """卡牌左上角带 +1/+2/+3 标记说明是同名重复船：招募只会给已有潜艇升级，不会补编队。"""
    cx = box[0] + box[2] / 2
    roi = min(_重复标记框, key=lambda n: abs(n[0] - cx))[1]
    reco = context.run_recognition(
        "考文垂潜艇重复标记",
        image,
        pipeline_override={"考文垂潜艇重复标记": {"roi": roi}},
    )
    if reco is None or not reco.hit:
        return False
    分数 = getattr(getattr(reco, "best_result", None), "score", 0) or 0
    logger.info(f"战备舰队获取：卡牌带重复标记（相似度 {float(分数):.2f}）")
    return True
def _扫描全部潜艇卡(context, image):
    """返回卡池里所有潜艇卡的类型文字框（不限制费用），用于未满编队时补满。

    编队里的潜艇没满 6 艘时，重复潜艇（+1/+2/+3）只会给已有潜艇升级，
    不会增加编队数量，这里直接跳过。
    """
    boxes = []
    for text, box in _全屏文字(context, image):
        if _是潜艇文本(text) and "考文垂" not in text:
            if 320 <= box[1] <= 690:
                if _是重复潜艇卡(context, image, box):
                    logger.info("战备舰队获取：跳过同名重复潜艇卡（只升级，不补编队）")
                    continue
                boxes.append(box)
    return boxes
def _扫描开局卡(context, image):
    """全屏识别开局卡片，返回 (考文垂识别框, [4费潜艇类型框...])。"""
    texts = _全屏文字(context, image)
    cov_box = None
    type_boxes = []
    cost_boxes = []
    for text, box in texts:
        if cov_box is None and ("考文垂" in text or "防驱" in text):
            cov_box = box
            continue
        if _是潜艇文本(text):
            type_boxes.append(box)
        if re.search(r"4", text) and 525 <= box[1] <= 610:
            cost_boxes.append(box)
    subs = []
    for tb in type_boxes:
        cx = tb[0] + tb[2] / 2
        if not any(abs(cx - (cb[0] + cb[2] / 2)) <= 75 for cb in cost_boxes):
            continue
        if _是重复潜艇卡(context, image, tb):
            logger.info("战备舰队获取：跳过同名重复4费潜艇卡（只升级，不补编队）")
            continue
        subs.append(tb)
    return cov_box, subs
# ========== 动作12：考文垂开局选考文垂 + 最多 2 只 4 费潜艇 ==========
@AgentServer.custom_action("select_coventry_start")
@_安全动作
class SelectCoventryStart(CustomAction):
    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        global _考文垂阶段, _决战E61战斗数, _考文垂E61已切, _阶段已添加, _阶段无船, _阶段已招募
        _考文垂阶段 = ""
        _决战E61战斗数 = 0
        _考文垂E61已切 = True
        _阶段已添加 = 0
        _阶段无船 = False
        _阶段已招募 = False
        image = _当前画面(context)
        cov_box, subs = _扫描开局卡(context, image)
        logger.info(f"考文垂开局：初始 4 费潜艇 {len(subs)} 只")
        已刷新 = False
        if len(subs) < 2:
            reco = context.run_recognition("战备舰队获取刷新", image)
            box = None
            if reco and reco.hit:
                best = getattr(reco, "best_result", None)
                box = getattr(best, "box", None) if best is not None else None
                if box is None:
                    box = getattr(reco, "box", None)
            if box:
                _点击框(context, box)
                logger.info("考文垂开局：4 费潜艇不足 2 只，刷新一次")
                time.sleep(1.5)
                image = _当前画面(context)
                cov_box, subs = _扫描开局卡(context, image)
                已刷新 = True
                logger.info(f"考文垂开局：刷新后 4 费潜艇 {len(subs)} 只，将全部选取")
            else:
                logger.warning("考文垂开局：未找到刷新按钮，按当前结果选择")
        if cov_box:
            _点击框(context, cov_box)
            logger.info("考文垂开局：选择考文垂")
        else:
            logger.warning("考文垂开局：未识别到考文垂，默认点击第一张卡")
            _点击框(context, [250, 480, 150, 40])
        选中 = subs if 已刷新 else subs[:2]
        for box in 选中:
            _点击框(context, box)
            logger.info("考文垂开局：选择 4 费潜艇（点击识别框）")
        logger.info(f"考文垂开局：共选择 {1 + len(选中)} 艘开局舰船")
        return True
# ========== 动作13：按费用/舰种招募 4 费潜艇 ==========
@AgentServer.custom_action("recruit_cost4_subs")
@_安全动作
class RecruitCost4Subs(CustomAction):
    """
    custom_action_param:
    { "count": 2 }
    """
    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        global _考文垂阶段, _阶段已添加, _阶段无船, _阶段已招募, _副官等级
        global _决战潜艇数, _决战潜艇已满
        if "决战考文垂招募B" in argv.node_name:
            _考文垂阶段 = "B"
        elif "决战考文垂招募C" in argv.node_name:
            _考文垂阶段 = "C"
        # 其余情况沿用 advance_e61_phase 已切好的第一关阶段
        if _考文垂阶段 not in ("B", "C", "D"):
            logger.info("考文垂招募：当前不在第一关 B/C/D 阶段，跳过考文垂招募")
            context.override_next(argv.node_name, ["决战招募识别"])
            return True
        # 编队已满 6 只潜艇：不再看 4 费潜艇卡、也不再刷新，只决定要不要用点数升级潜艇
        if _决战潜艇已满:
            image = _当前画面(context)
            if not _也许花点数(context, image):
                logger.info(f"考文垂招募：编队已满6只，跳过招募（阶段 {_考文垂阶段}）")
                _关闭招募页(context, image)
            context.override_next(argv.node_name, _考文垂后续流程)
            return True
        _阶段已招募 = True
        _阶段已添加 = 0
        _阶段无船 = False
        param = _取param(argv)
        count = int(param.get("count", 99))
        image = _当前画面(context)
        _, selected = _扫描开局卡(context, image)
        logger.info(f"考文垂招募：检测到 {len(selected)} 张 4 费潜艇卡")
        # 卡池里没有 4 费潜艇时刷新，最多刷新 3 次
        # 估算值/未知来源不能用来算缺口，否则会把“还缺很多”误判成“快满了”
        已知数量 = _决战潜艇数 if _潜艇数来源 in ("ocr", "cached") else 0
        缺口 = (6 - 已知数量) if 已知数量 > 0 else 2
        # 只有池子里一张能买的潜艇都没有时才刷新，避免把已有的可招募潜艇刷掉
        for _ in range(3):
            if 缺口 <= 0:
                break
            if selected:
                break
            if _扫描全部潜艇卡(context, image):
                break
            刷新 = _识别框(context.run_recognition("战备舰队获取刷新", image))
            if 刷新:
                _点击框(context, 刷新)
            else:
                # 刷新按钮是固定位置的蓝色按钮，识别失败时按坐标兜底
                context.tasker.controller.post_click(492, 667).wait()
            logger.info("考文垂招募：卡池潜艇不足，刷新一次")
            time.sleep(1.5)
            image = _当前画面(context)
            _, selected = _扫描开局卡(context, image)
            logger.info(f"考文垂招募：刷新后 4 费潜艇 {len(selected)} 张")
        if not selected and 缺口 > 0:
            # 编队未满 6 艘时，用任意费用的潜艇补满；已满则只做升级，不换船
            全部 = _扫描全部潜艇卡(context, image)
            logger.info(
                f"考文垂招募：卡池无 4 费潜艇，改为招募任意潜艇补满（缺 {缺口} 艘，候选 {len(全部)} 张）"
            )
            selected = 全部[:缺口]
        if not selected:
            logger.info("考文垂招募：刷新后仍无可招募潜艇，关闭招募")
            _关闭招募页(context, image)
            context.override_next(argv.node_name, _考文垂后续流程)
            return True
        上限 = min(int(count), 缺口)
        if 上限 <= 0:
            logger.info("考文垂招募：当前没有补编队名额，跳过招募")
            _关闭招募页(context, image)
            context.override_next(argv.node_name, _考文垂后续流程)
            return True
        选中 = selected[:上限]
        logger.info(f"考文垂招募：本次选择 {len(选中)} 艘（缺口 {缺口} 艘，参数上限 {count}）")
        for box in 选中:
            _点击框(context, box)
            logger.info("考文垂招募：选择潜艇（点击识别框）")
        time.sleep(0.5)
        招募数 = len(选中)
        if _确认战备招募(context):
            # 招募进的是战备舰队，编队数量按估算记录，等编队界面 OCR 校准
            _设置潜艇数(_决战潜艇数 + 招募数, "estimated")
            logger.info(f"考文垂招募：已确认招募 {招募数} 艘（编队数量待统计确认）")
        else:
            logger.warning("考文垂招募：未找到确认按钮，关闭招募")
            _关闭招募页(context, _当前画面(context))
        context.override_next(argv.node_name, _考文垂后续流程)
        return True
def _招募页已打开(context, image):
    return any("战备舰队获取" in t for t, _b in _全屏文字(context, image))
def _确认战备招募(context) -> bool:
    """点击战备舰队获取的“确定”：模板 → OCR → 固定坐标兜底，以招募页是否关闭判定成功。"""
    image = _当前画面(context)
    box = _识别框(context.run_recognition("决战战备确定", image))
    if not box:
        for t, b in _全屏文字(context, image):
            if "确定" in t:
                box = b
                break
    if box:
        _点击框(context, box)
        logger.info("考文垂招募：点击确定")
    else:
        context.tasker.controller.post_click(795, 668).wait()
        logger.info("考文垂招募：未识别到确定按钮，点击固定坐标")
    time.sleep(1.2)
    return not _招募页已打开(context, _当前画面(context))
# ========== 动作14/15：考文垂编队的返回节点 ==========
@AgentServer.custom_action("set_coventry_resume")
@_安全动作
class SetCoventryResume(CustomAction):
    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        global _考文垂返回节点
        param = _取param(argv)
        _考文垂返回节点 = str(param.get("resume", "") or "")
        logger.info(f"考文垂编队：结束后返回 {_考文垂返回节点}")
        return True
@AgentServer.custom_action("resume_coventry")
@_安全动作
class ResumeCoventry(CustomAction):
    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        global _考文垂返回节点
        if _考文垂返回节点:
            context.override_next(argv.node_name, [_考文垂返回节点])
        else:
            logger.warning("考文垂编队：未记录返回节点")
        return True
# ========== 动作16：编队界面逐艘点击可添加舰船 ==========
@AgentServer.custom_action("click_add_ship_once")
@_安全动作
class ClickAddShipOnce(CustomAction):
    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        image = _当前画面(context)
        # 添加一艘后界面会自动关闭，这里先重新点“添加舰船”打开列表
        add_reco = context.run_recognition("决战添加舰船", image)
        add_box = None
        if add_reco and add_reco.hit:
            best = getattr(add_reco, "best_result", None)
            add_box = getattr(best, "box", None) if best is not None else None
            if add_box is None:
                add_box = getattr(add_reco, "box", None)
        if add_box:
            _点击框(context, add_box)
            logger.info("考文垂编队：重新打开添加舰船界面")
            time.sleep(1.2)
            image = _当前画面(context)
        reco = context.run_recognition(
            "决战开局全屏OCR",
            image,
            pipeline_override={
                "决战开局全屏OCR": {
                    "roi": [48, 90, 450, 300],
                    "expected": ["潜艇", "考文垂", "防驱"],
                }
            },
        )
        boxes = []
        seen = set()
        if reco and reco.hit:
            # 只用 filtered_results（已按 expected 过滤），不要用 all_results
            for r in getattr(reco, "filtered_results", None) or []:
                t = getattr(r, "text", "")
                b = getattr(r, "box", None)
                if t and b and len(b) == 4:
                    key = tuple(int(v) for v in b)
                    if key not in seen:
                        seen.add(key)
                        boxes.append(key)
            if not boxes:
                best = getattr(reco, "best_result", None)
                if best is not None:
                    t = getattr(best, "text", "")
                    b = getattr(best, "box", None)
                    if t and b and len(b) == 4:
                        boxes.append(tuple(int(v) for v in b))
        if boxes:
            _点击框(context, boxes[0])
            logger.info(f"考文垂编队：点击添加 1 艘舰船（候选 {len(boxes)}）")
        else:
            logger.info("考文垂编队：没有可添加的舰船，退出编队")
            context.override_next(argv.node_name, ["考文垂退出编队"])
        return True
# ========== 动作17：选完开局船后使用紫貂技能购买经验 ==========
@AgentServer.custom_action("use_zidiao_skill")
@_安全动作
class UseZidiaoSkill(CustomAction):
    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        image = _当前画面(context)
        icon = context.run_recognition("决战检测紫貂技能", image)
        icon_box = _识别框(icon)
        if not icon_box:
            logger.info("考文垂开局：未检测到紫貂技能，跳过")
            return True
        _点击框(context, icon_box)
        logger.info("考文垂开局：使用紫貂技能（不购买经验值）")
        time.sleep(0.5)
        return True
# ========== 动作18：统计编队里的潜艇数量 ==========
@AgentServer.custom_action("count_fleet_subs")
@_安全动作
class CountFleetSubs(CustomAction):
    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        image = _当前画面(context)
        _设置潜艇数(_统计编队潜艇(context, image) or 0, "ocr")
        return True
# ========== 动作20：B点点击考文垂并离队 ==========
def _离队考文垂(context: Context) -> bool:
    image = _当前画面(context)
    texts = _全屏文字(context, image)
    target = None
    matched = ""
    # 优先精确找考文垂；只有在找不到时才退而用防驱
    for 关键字 in ("考文垂", "防驱"):
        for t, b in texts:
            if 关键字 in t:
                target = b
                matched = t
                break
        if target:
            break
    if not target:
        logger.warning("B点离队：未找到考文垂，跳过")
        return False
    x, y, w, h = target
    click_x = int(x + w / 2)
    context.tasker.controller.post_click(click_x, 270).wait()
    logger.info(f"B点离队：找到「{matched}」{target}，点击卡位（{click_x},270）")
    time.sleep(1.2)
    image = _当前画面(context)
    texts = _全屏文字(context, image)
    leave = None
    for t, b in texts:
        if "离队" in t:
            leave = b
            break
    if leave:
        x, y, w, h = leave
        context.tasker.controller.post_click(int(x + w / 2), int(y + h / 2)).wait()
        logger.info(f"B点离队：点击离队（{int(x + w / 2)},{int(y + h / 2)}）")
    else:
        context.tasker.controller.post_click(122, 309).wait()
        logger.info("B点离队：未识别到离队文字，点击固定坐标（122,309）")
    time.sleep(0.5)
    return True
@AgentServer.custom_action("remove_coventry")
@_安全动作
class RemoveCoventry(CustomAction):
    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        _离队考文垂(context)
        return True
# ========== 动作21：打开添加舰船前，B点先离队考文垂 ==========
@AgentServer.custom_action("add_ship_auto")
@_安全动作
class AddShipAuto(CustomAction):
    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        global _考文垂阶段
        if _当前关 == "1" and _考文垂阶段 == "B":
            _离队考文垂(context)
            _考文垂阶段 = "B_done"
        image = _当前画面(context)
        reco = context.run_recognition("决战添加舰船", image)
        box = _识别框(reco)
        if box:
            _点击框(context, box)
            logger.info("编队：打开添加舰船界面")
        else:
            logger.warning("编队：未找到添加舰船按钮")
        return True
# ========== 动作23：E6-1 第一关内按战斗次数切换 A/B/C 阶段 ==========
@AgentServer.custom_action("advance_e61_phase")
@_安全动作
class AdvanceE61Phase(CustomAction):
    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        global _考文垂阶段, _决战E61战斗数, _考文垂E61已切, _阶段已添加, _阶段无船, _阶段已招募
        if _考文垂E61已切:
            logger.info("考文垂阶段：本战斗已切换，跳过")
            return True
        _决战E61战斗数 += 1
        if _决战E61战斗数 == 1:
            _考文垂阶段 = "B"
        elif _决战E61战斗数 == 2:
            _考文垂阶段 = "C"
        else:
            _考文垂阶段 = "D"
        _考文垂E61已切 = True
        _阶段已添加 = 0
        _阶段无船 = False
        _阶段已招募 = False
        logger.info(f"考文垂阶段切换：{_考文垂阶段}（E6-1 第{_决战E61战斗数}战后）")
        return True
@AgentServer.custom_action("reset_e61_phase_flag")
@_安全动作
class ResetE61PhaseFlag(CustomAction):
    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        global _考文垂E61已切
        _考文垂E61已切 = False
        logger.info(f"考文垂阶段：战斗结束，准备切换下一阶段（当前第 {_当前关} 关）")
        # 战斗结束后的链路要按关卡分流，否则第二/三关会回到第一关的决策链
        # 第一关的决策链里带「考文垂第一关招募」，在第二/三关跑就会多招募一次
        # 走考文垂重置标记时，刚识别的是「决战点击继续」，没有「决战点击继续3/4」的框，
        # 所以这里用专用节点按「决战点击继续」的框再点一次继续
        # 注意：同一任务循环重新开始第一关时，上一轮第三关留下的 override_next
        # 仍在 Maa Context 里，因此第一关也必须显式覆写回本关节点
        if _当前关 == "3":
            context.override_next(argv.node_name, ["考文垂再点继续3"])
        elif _当前关 == "2":
            context.override_next(argv.node_name, ["考文垂再点继续2"])
        else:
            context.override_next(argv.node_name, ["[JumpBack]重新连接", "决战再点继续"])
        return True
# ========== 动作22：战斗结束后切换考文垂阶段 ==========
@AgentServer.custom_action("set_coventry_phase")
@_安全动作
class SetCoventryPhase(CustomAction):
    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        global _考文垂阶段
        param = _取param(argv)
        _考文垂阶段 = str(param.get("phase", ""))
        logger.info(f"考文垂阶段切换：{_考文垂阶段 or 'A'}")
        return True
# ========== 动作24：按阶段在添加舰船页选船（A可加考文垂，B/C不加） ==========
@AgentServer.custom_action("add_ship_phase")
@_安全动作
class AddShipPhase(CustomAction):
    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        global _阶段已添加, _阶段无船, _当前关
        image = _当前画面(context)
        texts = _全屏文字(context, image)
        page_open = any(
            ("选择舰船" in t) or ("快速编队" in t) for t, _b in texts
        )
        if not page_open:
            if any("开始出征" in t for t, _b in texts):
                logger.info("编队添加：已在出征准备页")
                return True
            map_sortie = None
            for t, b in texts:
                if t.strip() == "出征":
                    map_sortie = b
                    break
            if map_sortie:
                x, y, w, h = map_sortie
                context.tasker.controller.post_click(int(x + w / 2), int(y + h / 2)).wait()
                logger.info("编队添加：当前在地图，点击出征")
                time.sleep(1.2)
                return True
            logger.info("编队添加：未打开选择舰船页，继续后续流程")
            return True
        # 只有第一关、且处于 A 阶段时才允许加考文垂
        allow_coventry = (_当前关 == "1") and (_考文垂阶段 == "")
        names = [
            "潜艇",
            "大青花鱼",
            "射水鱼",
            "鹦鹉螺",
            "芬奇",
            "鹰",
            "潜",
            "IIIA",
            "lllA",
            "伊-201",
            "K-21",
            "M-296",
        ]
        if allow_coventry:
            names += ["考文垂", "防驱"]
        chosen = None
        for t, b in texts:
            # 只认左侧舰船列表区域，避免误点到编队卡位或筛选按钮
            if b[0] < 40 or b[0] > 260 or b[1] < 80 or b[1] > 420:
                continue
            if not any(n in t for n in names):
                continue
            if not allow_coventry and ("考文垂" in t or "防驱" in t):
                continue
            chosen = (t, b)
            break
        if not chosen:
            _阶段无船 = True
            logger.info("编队添加：没有可添加舰船，结束本阶段添加")
            context.override_next(argv.node_name, ["决战继续添加"])
            return True
        t, b = chosen
        x, y, w, h = b
        context.tasker.controller.post_click(int(x + w / 2), int(y + h / 2)).wait()
        _阶段已添加 += 1
        logger.info(
            f"编队添加：选择 {t}（阶段 {_考文垂阶段 or 'A'}，本阶段第 {_阶段已添加} 艘）"
        )
        time.sleep(0.5)
        return True
# ========== 动作25：选完一艘后决定继续加船还是去出征 ==========
@AgentServer.custom_action("after_add_select")
@_安全动作
class AfterAddSelect(CustomAction):
    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        stage = _考文垂阶段 or ""
        # 招募到几艘就加几艘：一直加到列表里没有可加的船，或编队已满 6 艘潜艇
        target = 99
        keep_adding = (not _阶段无船) and _阶段已添加 < target and not _决战潜艇已满
        logger.info(
            f"编队添加：本阶段已加 {_阶段已添加} 艘，目标 {target}，"
            f"{'继续添加' if keep_adding else '结束添加'}"
        )
        for _ in range(4):
            image = _当前画面(context)
            texts = _全屏文字(context, image)
            page_open = any(("选择舰船" in t) or ("快速编队" in t) for t, _b in texts)
            prep = any("开始出征" in t for t, _b in texts)
            add_box = _识别框(context.run_recognition("决战添加舰船", image))
            if keep_adding and (page_open or add_box):
                if page_open:
                    context.override_next(argv.node_name, ["决战次级添加"])
                    return True
                _点击框(context, add_box)
                logger.info("编队添加：重新打开选择舰船列表")
                time.sleep(1.2)
                context.override_next(argv.node_name, ["决战次级添加"])
                return True
            if not keep_adding and (page_open or (add_box and not prep)):
                self._点退出(context, image)
                time.sleep(1.2)
                continue
            if prep:
                logger.info("编队添加：已在出征准备页，结束添加")
                context.override_next(argv.node_name, ["考文垂统计编队A"])
                return True
            sortie = None
            fleet_btn = None
            for t, b in texts:
                s = t.strip()
                if s == "出征":
                    sortie = b
                elif s == "编队":
                    fleet_btn = b
            if keep_adding and fleet_btn:
                _点击框(context, fleet_btn)
                logger.info("编队添加：回到地图，重新进入编队加船")
                time.sleep(1.5)
                context.override_next(argv.node_name, ["决战添加舰船"])
                return True
            if sortie:
                _点击框(context, sortie)
                logger.info("编队添加：在地图点击出征，进入出征准备页")
                time.sleep(1.5)
                context.override_next(argv.node_name, ["考文垂统计编队A"])
                return True
            logger.info("编队添加：未识别到可用界面，交给大破检测")
            time.sleep(0.5)
        context.override_next(argv.node_name, ["考文垂统计编队A"])
        return True
    @staticmethod
    def _点退出(context, image):
        box = _识别框(context.run_recognition("决战退出添加", image))
        if box:
            _点击框(context, box)
        else:
            context.tasker.controller.post_click(74, 34).wait()
            time.sleep(0.2)
# ========== 动作29：第二关开局先点编队统计潜艇数再退出 ==========
@AgentServer.custom_action("count_fleet_and_exit")
@_安全动作
class CountFleetAndExit(CustomAction):
    """进入编队界面统计潜艇数（用于判断是否已满6只），然后退出编队。"""
    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        global _决战潜艇数, _决战潜艇已满
        image = _当前画面(context)
        box = _识别框(context.run_recognition("决战检查编队", image))
        if not box:
            # 地图页底部的“编队”是文字按钮，用 OCR 兜底
            for t, b in _全屏文字(context, image):
                if "编队" in t and b[1] > 400:
                    box = tuple(int(v) for v in b)
                    break
        if not box:
            logger.info("编队统计：当前页面没有编队入口，跳过")
            return True
        _点击框(context, box)
        logger.info("编队统计：进入编队界面")
        time.sleep(1.2)
        image = _当前画面(context)
        _设置潜艇数(_统计编队潜艇(context, image) or 0, "ocr")
        image = _当前画面(context)
        exit_box = _识别框(context.run_recognition("决战退出编队", image))
        if exit_box:
            _点击框(context, exit_box)
            logger.info("编队统计：退出编队界面")
            time.sleep(1.0)
        return True
def _奖励标记区域(context, image, box):
    """按被点节点的名字（如 C1）找到地图上的同名标签，返回标签周边的判定区域。

    弹出「请选择前进点」时，被点的是弹窗里的选项按钮，奖励箱在地图上同名标签的上方，
    所以不能只看点击框周边。
    """
    x, y, w, h = box
    文本 = _全屏文字(context, image)
    候选 = [(t, b) for t, b in 文本 if re.fullmatch(r"[A-Z]\d", t.strip())]
    if not 候选:
        # 弹窗压暗后地图标签可能读不到，提亮后再试一次
        候选 = [
            (t, b)
            for t, b in _全屏文字(context, _提亮图片(image))
            if re.fullmatch(r"[A-Z]\d", t.strip())
        ]
    if not 候选:
        return None
    中心x = x + w / 2
    中心y = y + h / 2
    名字 = min(
        候选,
        key=lambda c: abs(c[1][0] + c[1][2] / 2 - 中心x) + abs(c[1][1] + c[1][3] / 2 - 中心y),
    )[0].strip()
    同名 = [c for c in 候选 if c[0].strip() == 名字]
    同名.sort(key=lambda c: c[1][1])
    标签x, 标签y, 标签w, 标签h = 同名[0][1]
    if abs(标签y - y) < 50:
        # 只读到弹窗里那一个，说明地图标签没识别出来，放弃这次配对
        logger.info(f"前进点：只找到弹窗内的标签 {名字}，地图标签未识别")
        return None
    logger.info(f"前进点：被点节点名 {名字}，地图标签 {(标签x, 标签y, 标签w, 标签h)}")
    return [
        max(0, int(标签x - 90)),
        max(0, int(标签y - 90)),
        int(标签w + 180),
        int(标签h + 160),
    ]

def _放大OCR找奖励计数(context, image, roi, 倍数=3) -> str:
    """奖励计数数字很小，OCR 常读丢：把区域裁剪后放大再识别 x/y。"""
    try:
        import numpy as np
        arr = np.asarray(image)
        roi_x, roi_y, roi_w, roi_h = [int(v) for v in roi]
        裁剪 = arr[roi_y:roi_y + roi_h, roi_x:roi_x + roi_w]
        if 裁剪.size == 0:
            return ""
        放大 = np.repeat(np.repeat(裁剪, 倍数, axis=0), 倍数, axis=1)
    except Exception:
        return ""
    reco = context.run_recognition(
        "决战开局全屏OCR",
        放大,
        pipeline_override={
            "决战开局全屏OCR": {
                "roi": [0, 0, int(放大.shape[1]), int(放大.shape[0])],
                "expected": [],
            },
        },
    )
    if not reco or not reco.hit:
        return ""
    for r in list(getattr(reco, "all_results", None) or []) + list(
        getattr(reco, "filtered_results", None) or []
    ):
        t = str(getattr(r, "text", ""))
        if re.search(r"\d+\s*/\s*\d+", t):
            return t
    return ""

def _保存调试图片(image, name):
    """把当前截图存到 install/debug 下，便于核对识别（agent 环境没有 cv2/PIL，这里手写 PNG）。"""
    try:
        import struct
        import zlib
        import numpy as np
        arr = np.asarray(image)
        if arr.ndim == 2:
            arr = np.stack([arr] * 3, axis=-1)
        rgb = arr[:, :, :3].astype(np.uint8)
        高, 宽 = rgb.shape[:2]
        原始行 = b"".join(b"\x00" + rgb[i].tobytes() for i in range(高))
        def _块(tag, data):
            return struct.pack(">I", len(data)) + tag + data + struct.pack(
                ">I", zlib.crc32(tag + data) & 0xFFFFFFFF
            )
        png = (
            b"\x89PNG\r\n\x1a\n"
            + _块(b"IHDR", struct.pack(">IIBBBBB", 宽, 高, 8, 2, 0, 0, 0))
            + _块(b"IDAT", zlib.compress(原始行, 3))
            + _块(b"IEND", b"")
        )
        目录 = os.path.join(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "debug"
        )
        with open(os.path.join(目录, name), "wb") as f:
            f.write(png)
        logger.info(f"前进点：已保存判定截图 debug/{name}")
    except Exception as e:
        logger.warning(f"前进点：保存判定截图失败（{e}）")

# ========== 动作28：选择前进点，并识别该点是否为奖励点 ==========
@AgentServer.custom_action("pick_advance_point")
@_安全动作
class PickAdvancePoint(CustomAction):
    """点击前进点，同时判断节点右侧是否有 x/y 奖励计数，用于决定是否追击。"""
    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        global _当前奖励点, _当前BOSS点
        _当前BOSS点 = False
        image = _当前画面(context)
        reco = context.run_recognition("决战前进点选择X1", image)
        box = _识别框(reco)
        if not box:
            logger.warning("前进点：未识别到前进点，跳过")
            return True
        x, y, w, h = box
        _当前奖励点 = False
        # 弹出“请选择前进点”时画面会被压暗，箱子模板分数会掉到 0.6 左右；
        # 而且奖励标记在“地图上的同名标签”旁边，不在被点的选项按钮附近。
        # 所以先按节点名找到地图标签，再在标签周边找箱子/计数。
        区域文本 = []
        判定区域 = _奖励标记区域(context, image, box)
        if 判定区域:
            箱 = context.run_recognition(
                "决战奖励箱图标",
                image,
                pipeline_override={
                    "决战奖励箱图标": {"roi": 判定区域, "threshold": 0.55},
                },
            )
            if 箱 and 箱.hit:
                _当前奖励点 = True
                分数 = getattr(getattr(箱, "best_result", None), "score", 0) or 0
                logger.info(
                    f"前进点：地图标签旁有奖励箱图标（相似度 {float(分数):.2f}），本点为奖励点（区域 {判定区域}）"
                )
            else:
                计数 = _放大OCR找奖励计数(context, image, 判定区域, 3)
                if 计数:
                    _当前奖励点 = True
                    logger.info(f"前进点：地图标签旁识别到奖励计数「{计数}」，本点为奖励点")
                else:
                    分数 = getattr(getattr(箱, "best_result", None), "score", 0) or 0
                    logger.info(f"前进点：地图标签旁未找到奖励标记（箱子最高相似度 {float(分数):.2f}）")
        else:
            logger.info("前进点：未找到地图上的同名标签，改用节点周边判定")
        # 兜底：节点周边直接找箱子 / x/y 计数
        if not _当前奖励点:
            for 尝试区域 in (
                [max(0, int(x - 150)), max(0, int(y - 150)), int(w + 300), int(h + 150)],
                [max(0, int(x - 220)), max(0, int(y - 220)), int(w + 440), int(h + 220)],
            ):
                箱 = context.run_recognition(
                    "决战奖励箱图标",
                    image,
                    pipeline_override={
                        "决战奖励箱图标": {"roi": 尝试区域, "threshold": 0.55},
                    },
                )
                if 箱 and 箱.hit:
                    _当前奖励点 = True
                    分数 = getattr(getattr(箱, "best_result", None), "score", 0) or 0
                    logger.info(
                        f"前进点：节点附近有奖励箱图标（相似度 {float(分数):.2f}），本点为奖励点（区域 {尝试区域}）"
                    )
                    break
        if not _当前奖励点:
            roi = [
                max(0, int(x - 30)),
                max(0, int(y - 120)),
                int(w + 200),
                int(h + 170),
            ]
            reco2 = context.run_recognition(
                "决战开局全屏OCR",
                image,
                pipeline_override={
                    "决战开局全屏OCR": {"roi": roi, "expected": []},
                },
            )
            if reco2 and reco2.hit:
                for r in list(getattr(reco2, "all_results", None) or []) + list(
                    getattr(reco2, "filtered_results", None) or []
                ):
                    t = str(getattr(r, "text", ""))
                    if t:
                        区域文本.append(t)
                    if re.search(r"\d+\s*/\s*\d+", t):
                        _当前奖励点 = True
                        logger.info(f"前进点：识别到奖励计数「{t}」，本点为奖励点")
                        break
        # 再保底：奖励计数数字很小，把节点周边放大 3 倍后再 OCR 一次找 x/y
        if not _当前奖励点:
            放大文本 = _放大OCR找奖励计数(
                context,
                image,
                [max(0, int(x - 120)), max(0, int(y - 170)), int(w + 340), int(h + 230)],
                3,
            )
            if 放大文本:
                _当前奖励点 = True
                logger.info(f"前进点：放大后识别到奖励计数「{放大文本}」，本点为奖励点")
            else:
                _保存调试图片(image, f"前进点_{time.strftime('%H%M%S')}.png")
        if not _当前奖励点:
            logger.info(f"前进点：无奖励标记，本点不追击；区域文本={区域文本}")
        _点击框(context, box)
        logger.info(f"前进点：点击「{box}」")
        return True
# ========== 动作34：第三关更换副官（全屏找奇尔沙治，找不到翻页，最后关弹窗） ==========
@AgentServer.custom_action("pick_adjutant")
@_安全动作
class PickAdjutant(CustomAction):
    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        param = _取param(argv)
        目标 = str(param.get("name", "奇尔沙治"))
        # 等待进入关卡选择页的转场动画结束
        time.sleep(1.0)
        # 点副官立绘打开副官详情面板；用右上角 X 判断面板是否真的打开
        面板已开 = False
        for _尝试 in range(3):
            context.tasker.controller.post_click(142, 399).wait()
            time.sleep(1.2)
            image = _当前画面(context)
            if _识别框(context.run_recognition("副官关闭2", image)):
                面板已开 = True
                break
            logger.info("副官：点击立绘后未检测到副官面板，重试")
            time.sleep(0.8)
        if not 面板已开:
            logger.warning("副官：副官面板未打开，跳过更换直接进关")
            context.override_next(argv.node_name, ["进入沉默战士决战E6-3"])
            return True
        for _ in range(6):
            image = _当前画面(context)
            if _识别框(context.run_recognition("考文垂副官奇尔沙治图标", image)):
                context.tasker.controller.post_click(831, 575).wait()
                logger.info(f"副官：已点击替换，切换为「{目标}」")
                time.sleep(0.9)
                image = _当前画面(context)
                关闭 = _识别框(context.run_recognition("副官关闭2", image))
                if 关闭:
                    _点击框(context, 关闭)
                    logger.info("副官：关闭副官面板")
                    time.sleep(0.6)
                context.override_next(argv.node_name, ["进入沉默战士决战E6-3"])
                return True
            # 当前页不是目标副官，点右侧 >>> 翻页
            context.tasker.controller.post_click(1188, 375).wait()
            logger.info("副官：当前页不是目标副官，翻页")
            time.sleep(0.9)
            image = _当前画面(context)
            if not _识别框(context.run_recognition("副官关闭2", image)):
                logger.warning("副官：翻页后面板消失，停止翻页")
                break
        logger.info("副官：未找到目标副官，关闭面板直接进关")
        context.override_next(argv.node_name, ["副官关闭2"])
        return True
# ========== 动作33：第三关 BOSS 点使用奇尔沙治技能 ==========
@AgentServer.custom_action("use_boss_vice_skill")
@_安全动作
class UseBossViceSkill(CustomAction):
    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        image = _当前画面(context)
        reco = context.run_recognition("考文垂奇尔沙治技能图标", image)
        box = _识别框(reco)
        if not box:
            logger.info("第三关BOSS：未检测到奇尔沙治技能，跳过")
            return True
        _点击框(context, box)
        logger.info("第三关BOSS：使用奇尔沙治技能")
        time.sleep(0.5)
        return True
def _处理船坞已满(context):
    """检测「舰船船坞已满」弹窗。

    返回 "dismantle"：已点「解装」，调用方要把 next 接到 拆船点击添加；
    返回 "closed"：未开启自动拆船，只关掉弹窗；
    返回 ""：没有该弹窗。
    """
    image = _当前画面(context)
    命中 = False
    for t, _b in _全屏文字(context, image):
        if "船坞已满" in t or "船舱已满" in t:
            命中 = True
            break
    if not 命中:
        return ""
    if _决战自动拆船:
        box = _识别框(context.run_recognition("决战解装", image))
        if box:
            _点击框(context, box)
            logger.info("船坞已满：已点击「解装」，开始自动拆船")
            time.sleep(1.2)
            return "dismantle"
        logger.warning("船坞已满：未识别到「解装」按钮，改为关闭弹窗")
    # 没开自动拆船：直接关弹窗，避免模态框卡住流程
    logger.warning("船坞已满：未开启自动拆船，关闭弹窗后继续（请清理船坞）")
    context.tasker.controller.post_click(874, 204).wait()
    time.sleep(1.2)
    return "closed"

# ========== 动作32：标记当前正在打第几关 ==========
@AgentServer.custom_action("set_current_stage")
@_安全动作
class SetCurrentStage(CustomAction):
    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        global _当前关, _当前BOSS点, _副官等级, _考文垂阶段
        param = _取param(argv)
        _当前关 = str(param.get("stage", "1"))
        _当前BOSS点 = False
        # 进入新关卡后副官等级重置为 1 级
        _副官等级 = 1
        # 第二关/第三关不加考文垂：把阶段置为非空值，避免被当成第一关 A 阶段
        if _当前关 != "1":
            _考文垂阶段 = "非第一关"
        else:
            # 新开第一关：编队潜艇数重新统计
            _重置状态()
        # 仅第二关节点原本带 Click 动作，被本动作替换后需要补点；第一/三关原本不点击
        if param.get("click"):
            image = _当前画面(context)
            box = _识别框(context.run_recognition(argv.node_name, image))
            if box:
                _点击框(context, box)
            # 停在关卡详情页（有「挑战中」按钮）时，点它才真正进入关卡
            time.sleep(1.2)
            image = _当前画面(context)
            for t, b in _全屏文字(context, image):
                if any(k in t for k in ("挑战中", "继续挑战", "继续进攻")):
                    _点击框(context, b)
                    logger.info(f"决战关卡：点击「{t}」进入第 {_当前关} 关")
                    time.sleep(1.5)
                    break
            # 进关前若弹出「舰船船坞已满」：开了自动拆船就走拆船流程，否则关掉弹窗
            船坞结果 = _处理船坞已满(context)
            if 船坞结果 == "dismantle":
                context.override_next(argv.node_name, ["拆船点击添加"])
                return True
            if 船坞结果 == "closed":
                image = _当前画面(context)
                for t, b in _全屏文字(context, image):
                    if any(k in t for k in ("挑战中", "继续挑战", "继续进攻")):
                        _点击框(context, b)
                        logger.info(f"决战关卡：关闭船坞弹窗后重新点击「{t}」")
                        time.sleep(1.5)
                        break
        logger.info(f"决战关卡：当前第 {_当前关} 关")
        return True
# ========== 动作31：标记当前战斗为 BOSS 点 ==========
@AgentServer.custom_action("mark_boss_point")
@_安全动作
class MarkBossPoint(CustomAction):
    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        global _当前BOSS点
        _当前BOSS点 = True
        logger.info("决战战斗：识别到BOSS点，标记为BOSS战")
        return True
# ========== 动作27：仅在奖励点追击，其余一律放弃追击 ==========
@AgentServer.custom_action("pursue_if_reward")
@_安全动作
class PursueIfReward(CustomAction):
    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        if _当前BOSS点:
            点击继续 = [
                {"1": "决战点击继续BOSS", "2": "决战点击继续BOSS3", "3": "决战点击继续BOSS4"}.get(
                    _当前关, "决战点击继续BOSS"
                )
            ]
        else:
            点击继续 = [
                {"1": "决战点击继续", "2": "决战点击继续3", "3": "决战点击继续4"}.get(
                    _当前关, "决战点击继续"
                )
            ]
        if _当前奖励点 or _当前BOSS点:
            logger.info("决战追击：当前前进点是奖励点" if _当前奖励点 else "决战追击：当前前进点是BOSS点，按奖励点执行追击")
            context.override_next(
                argv.node_name,
                [
                    "决战追击检查SS1",
                    "决战追击检查SS2",
                    "决战追击检查SS3",
                    "决战追击检查SS4",
                    "决战追击检查SS5",
                    "决战追击点击",
                ]
                + 点击继续,
            )
            return True
        image = _当前画面(context)
        box = None
        for t, b in _全屏文字(context, image):
            if "放弃" in t:
                box = tuple(int(v) for v in b)
                break
        if box:
            _点击框(context, box)
            logger.info("决战追击：非奖励点，已点击放弃追击")
            time.sleep(0.8)
            context.override_next(argv.node_name, 点击继续)
        else:
            logger.info("决战追击：非奖励点，交由放弃节点处理")
            context.override_next(argv.node_name, ["决战追击放弃"] + 点击继续)
        return True
# ========== 动作30：第二关备战环节结束后使用紫貂技能 ==========
@AgentServer.custom_action("use_zidiao_after_prep")
@_安全动作
class UseZidiaoAfterPrep(CustomAction):
    """刚进关卡一定是备战（战备舰队获取），必须等备战结束后才点技能；每关只点一次。"""
    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        global _第二关紫貂已用
        后续 = ["[JumpBack]重新连接", "决战进入编队界面3", "[JumpBack]决战请选择前进点",
                "[JumpBack]决战招募", "决战识别boss点2", "[JumpBack]决战检测等级", "决战进入编队"]
        if _第二关紫貂已用:
            logger.info("第二关紫貂技能：本关已使用过，跳过")
            context.override_next(argv.node_name, 后续)
            return True
        image = _当前画面(context)
        if any("战备舰队获取" in t for t, _b in _全屏文字(context, image)):
            logger.info("第二关紫貂技能：备战环节未结束，暂不点击")
            context.override_next(argv.node_name, 后续)
            return True
        box = _识别框(context.run_recognition("决战检测紫貂技能2", image))
        if not box:
            logger.info("第二关紫貂技能：未识别到技能图标，跳过")
            context.override_next(argv.node_name, 后续)
            return True
        _点击框(context, box)
        _第二关紫貂已用 = True
        logger.info("第二关紫貂技能：备战结束，已使用紫貂技能")
        time.sleep(0.5)
        context.override_next(argv.node_name, 后续)
        return True
def _是潜艇文本(text) -> bool:
    """潜艇判定：潜艇/导潜都算；OCR 偶尔读成“潜(E国)”“潜般(C国)”也要认。"""
    t = str(text).strip()
    if not t or "防驱" in t:
        return False
    if any(
        k in t
        for k in (
            "驱逐",
            "轻巡",
            "重巡",
            "战列",
            "战巡",
            "航战",
            "航母",
            "轻母",
            "装母",
            "雷巡",
            "导驱",
        )
    ):
        return False
    if "潜艇" in t or "导潜" in t:
        return True
    # 编队卡片类型标签带国家括号；以“潜”开头且带括号时，第二个字被 OCR 读错/漏读也按潜艇算
    if re.match(r"^\s*潜", t) and ("（" in t or "(" in t):
        return True
    if "艇" in t and ("（" in t or "(" in t):
        return True
    return False

def _读取潜艇卡片框(context, image=None):
    """读取编队界面潜艇卡类型标签的 OCR 框。

    返回 (每个潜艇卡的代表框列表或 None, 本次原始 OCR 结果数)。
    None 表示当前不在编队卡片区/识别失败；空列表表示界面在但没读到潜艇。
    """
    reco = context.run_recognition(
        "决战编队潜艇计数",
        image if image is not None else _当前画面(context),
    )
    if not reco or not reco.hit:
        return None, 0
    results = list(getattr(reco, "filtered_results", None) or [])
    if not results:
        results = list(getattr(reco, "all_results", None) or [])
    cells = {}
    for r in results:
        if not _是潜艇文本(getattr(r, "text", "")):
            continue
        b = getattr(r, "box", None)
        if b and len(b) == 4:
            cell = (int((b[0] + b[2] / 2) // 70), int((b[1] + b[3] / 2) // 35))
            if cell not in cells or int(b[2]) > cells[cell][2]:
                cells[cell] = [int(v) for v in b]
    return list(cells.values()), len(results)
def _数受损潜艇(潜艇卡框, 伤害框列表) -> int:
    """按卡片横向位置把大破/中破颜色框归到潜艇卡上，同一艘只计一次。"""
    受损卡 = set()
    for i, card in enumerate(潜艇卡框):
        for box in 伤害框列表:
            # 血条颜色块从卡片左缘开始（实测 [212,425,...] 对应卡片 [209,380,...]），按横向区间归属
            if card[0] - 25 <= box[0] <= card[0] + card[2]:
                受损卡.add(i)
                break
    return len(受损卡)
def _统计编队潜艇(context, image=None):
    """在编队界面统计潜艇数量（按位置去重，避免同名标签合并/漏算）；识别不到返回 None。"""
    cards, 原始数 = _读取潜艇卡片框(context, image)
    if cards is None:
        logger.warning("决战编队：未能统计潜艇（当前界面不在编队卡片区），保留原值")
        return None
    if not cards:
        return None
    logger.info(f"决战编队：潜艇标签 {原始数} 个，按位置去重后 {len(cards)} 只")
    return len(cards)

# ========== 动作19：满6只潜艇前不购买经验 ==========
@AgentServer.custom_action("buy_exp_if_full")
@_安全动作
class BuyExpIfFull(CustomAction):
    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        global _副官等级
        image = _当前画面(context)
        # 每次购买前都现场数一次真实潜艇数，避免持久化/估算值错误导致误判满编
        count = _统计编队潜艇(context, image)
        if count:
            _设置潜艇数(count, "ocr")
        if not _决战潜艇已满:
            logger.info("决战编队：未满6只潜艇，跳过购买经验值")
            # 不买经验时必须推进流程，否则会回到“检查可购买经验值”形成死循环
            context.override_next(argv.node_name, ["决战进入编队"])
            return True
        # 购买经验前先选中一艘潜艇，确保点数升的是潜艇而不是副官/考文垂
        image = _当前画面(context)
        reco = context.run_recognition("决战编队潜艇计数", image)
        sub_boxes = []
        if reco and reco.hit:
            results = list(getattr(reco, "filtered_results", None) or [])
            if not results:
                results = list(getattr(reco, "all_results", None) or [])
            for r in results:
                t = str(getattr(r, "text", ""))
                if _是潜艇文本(t):
                    b = getattr(r, "box", None)
                    if b:
                        sub_boxes.append(b)
        if sub_boxes:
            _点击框(context, sub_boxes[0])
            logger.info(f"决战编队：已选中潜艇 {sub_boxes[0]}，准备升级")
            time.sleep(0.4)
        # 副官满 9 级后不再买经验，点数留给战备舰队获取招募潜艇
        等级 = _读取副官等级(context)
        if 等级 is not None:
            _副官等级 = 等级
        if _副官等级 >= 9:
            logger.info(f"决战编队：副官已 Lv.{_副官等级}，不买经验，点数留给招募潜艇")
            context.override_next(argv.node_name, ["决战进入编队"])
            return True
        # 点数够就一直买，直到不足 5 点、购买无效或副官升到 9 级
        购买次数 = 0
        while 购买次数 < 20:
            之前 = _读取点数(context)
            if 之前 is None:
                break
            _点击框(context, [106, 652, 108, 39])
            购买次数 += 1
            logger.info(f"决战编队：第 {购买次数} 次购买5经验值（购买前点数 {之前}）")
            新值 = 之前
            for _ in range(4):
                time.sleep(0.6)
                新值 = _读取点数(context)
                if 新值 is None or 新值 < 之前:
                    break
            等级 = _读取副官等级(context)
            if 等级 is not None:
                _副官等级 = 等级
                if _副官等级 >= 9:
                    logger.info(f"决战编队：副官升到 Lv.{_副官等级}，停止购买经验")
                    break
            if 新值 is not None and 新值 >= 之前:
                logger.info(f"决战编队：购买后点数未减少（{之前}→{新值}），停止购买")
                break
        if 购买次数 == 0:
            logger.info("决战编队：未读到可用点数，跳过购买经验值")
        context.override_next(argv.node_name, ["决战进入编队"])
        return True

# ========== 动作：检测副官等级，决定买经验还是把点数留给招募潜艇 ==========
@AgentServer.custom_action("check_level_before_exp")
@_安全动作
class CheckLevelBeforeExp(CustomAction):
    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        global _副官等级, _决战潜艇数, _决战潜艇已满
        image = _当前画面(context)
        # 编队没满 6 只潜艇之前，点数一律留着招募，连“检查点数”都不进
        数量 = _统计编队潜艇(context, image)
        if 数量 is not None:
            _设置潜艇数(数量, "ocr")
        if not _决战潜艇已满:
            数量描述 = f"{_决战潜艇数} 只" if _决战潜艇数 > 0 else "数量未知"
            logger.info(f"副官等级：编队{数量描述}，未满6只，不买经验，点数留给招募")
            context.override_next(argv.node_name, ["决战进入编队"])
            return True
        等级 = _读取副官等级(context, image)
        if 等级 is not None:
            _副官等级 = 等级
        if _副官等级 >= 9:
            logger.info(f"副官等级：当前 Lv.{_副官等级}，不再买经验，点数留给招募潜艇")
            context.override_next(argv.node_name, ["决战进入编队"])
        else:
            logger.info(f"副官等级：当前 Lv.{_副官等级}，检查点数并买经验")
            # 点数不足 5 时 决战检测拥有点数 会失败，必须兜底进编队，否则会超时报错
            context.override_next(argv.node_name, ["决战检测拥有点数", "决战进入编队"])
        return True

def _扫描潜艇卡(context, image):
    """战备舰队获取界面：返回 [(费用, 卡牌点击框)]，点击框取在立绘区域。"""
    texts = _全屏文字(context, image)
    type_boxes = []
    cost_items = []
    for text, box in texts:
        # 只升级潜艇；考文垂/防驱卡不参与升级
        if _是潜艇文本(text) and "考文垂" not in text:
            type_boxes.append(box)
        m = re.search(r"[xX×]\s*(\d+)", text)
        if not m and re.fullmatch(r"\d+", text.strip()):
            m = re.match(r"(\d+)", text.strip())
        if m and 535 <= box[1] <= 600:
            cost_items.append((int(m.group(1)), box))
    cards = []
    for tb in type_boxes:
        cx = tb[0] + tb[2] / 2
        for cost, cb in cost_items:
            if abs(cx - (cb[0] + cb[2] / 2)) <= 80:
                # 类型文字在卡片下部，往上取立绘区域，保证点到卡牌本体
                cards.append((cost, [tb[0], max(0, tb[1] - 160), tb[2], 80]))
                break
    return cards

def _也许花点数(context, image=None) -> bool:
    """点数花费的唯一入口：编队满 6 只 + 副官 Lv.9 后，用点数买重复潜艇升级。

    返回 True 表示已花点数（招募页已由“确定”关闭）；False 表示没花，调用方自行关闭招募页。
    """
    global _副官等级
    if image is None:
        image = _当前画面(context)
    等级 = _读取副官等级(context, image)
    if 等级 is not None and _副官等级 <= 等级 <= _副官等级 + 1:
        _副官等级 = 等级
    if not _决战潜艇已满:
        if _当前关 == "1":
            logger.info(
                f"点数：编队 {_决战潜艇数} 只（来源 {_潜艇数来源}），未满6只，点数留给招募"
            )
        else:
            logger.info(
                f"点数：编队 {_决战潜艇数} 只（来源 {_潜艇数来源}），未满6只，"
                f"第{_当前关}关不招募新潜艇、不买升级"
            )
        return False
    if _副官等级 < 9:
        logger.info(f"点数：副官 Lv.{_副官等级}，未到9级，点数先买经验")
        return False
    已花 = _购买潜艇升级(context, image)
    if 已花:
        logger.info("点数：编队已满6只、副官已满9级，已用点数升级潜艇")
    return 已花

def _购买潜艇升级(context, image):
    """副官满9级、且编队已满6只潜艇后：用点数升级潜艇（同名潜艇 +1）。"""
    # 潜艇没满 6 艘前，点数一律用于招募补满，不做升级
    if _决战潜艇数 < 6:
        logger.info(f"战备舰队获取：编队仅 {_决战潜艇数} 只潜艇，未满6只，不买升级")
        return False
    if _副官等级 < 9:
        logger.info(f"战备舰队获取：副官仅 Lv.{_副官等级}，未到9级，不招募潜艇")
        return False
    for _ in range(2):
        cards = [
            (cost, box)
            for cost, box in _扫描潜艇卡(context, image)
            if _是重复潜艇卡(context, image, box)
        ]
        点数 = _读取战备点数(context, image)
        logger.info(f"战备舰队获取：可升级的重复潜艇卡 {len(cards)} 张，当前点数 {点数}")
        if 点数 is None:
            return False
        cards.sort(key=lambda c: -c[0])
        剩余 = 点数
        已买 = 0
        for cost, box in cards:
            if cost > 剩余:
                continue
            _点击框(context, box)
            剩余 -= cost
            已买 += 1
            logger.info(f"战备舰队获取：招募潜艇，花费 {cost} 点，剩余 {剩余}")
            time.sleep(0.6)
        if 已买:
            确定 = _识别框(context.run_recognition("决战战备确定", _当前画面(context)))
            if 确定:
                _点击框(context, 确定)
                logger.info("战备舰队获取：已点击确定")
                time.sleep(1.2)
            return True
        刷新 = _识别框(context.run_recognition("战备舰队获取刷新", _当前画面(context)))
        if not 刷新:
            return False
        _点击框(context, 刷新)
        logger.info("战备舰队获取：没有可购买的升级潜艇，刷新一次")
        time.sleep(1.5)
        image = _当前画面(context)
    return False

def _补满潜艇(context) -> int:
    """在第一关战备舰队获取页用点数招募潜艇补满 6 只，返回本次招募数量。"""
    global _决战潜艇数, _决战潜艇已满
    if _当前关 != "1":
        logger.info(f"第{_当前关}关：按规则不招募新潜艇，跳过补满")
        return 0
    # 只有实测/缓存的数量才拿来算缺口，估算值不可信
    已知数量 = _决战潜艇数 if _潜艇数来源 in ("ocr", "cached") else 0
    # 未知（0）时保守按缺 2 艘处理，避免一次点满导致超编
    缺口 = (6 - 已知数量) if 已知数量 > 0 else 2
    if 缺口 <= 0:
        return 0
    image = _当前画面(context)
    for _ in range(3):
        全部 = _扫描全部潜艇卡(context, image)
        # 池子里只要有能买的新潜艇就先买下来，不要为了凑够数量把它刷掉
        if 全部:
            break
        刷新 = _识别框(context.run_recognition("战备舰队获取刷新", image))
        if 刷新:
            _点击框(context, 刷新)
        else:
            context.tasker.controller.post_click(492, 667).wait()
        logger.info("战备舰队获取：潜艇不足，刷新一次")
        time.sleep(1.5)
        image = _当前画面(context)
    全部 = _扫描全部潜艇卡(context, image)
    logger.info(f"战备舰队获取：可招募潜艇 {len(全部)} 张（缺 {缺口} 艘）")
    if not 全部:
        return 0
    选中 = 全部[:缺口]
    for box in 选中:
        _点击框(context, box)
        logger.info("战备舰队获取：选择潜艇补满编队")
    time.sleep(0.5)
    if not _确认战备招募(context):
        logger.warning("战备舰队获取：确认失败")
        return 0
    # 招募只是把潜艇放进战备舰队，编队里到底有几只以编队界面统计为准，这里不改数量
    logger.info(f"战备舰队获取：已招募 {len(选中)} 艘进战备舰队，编队数量待统计确认")
    # 招募页必须关掉：页面留着时编队数量仍是旧值，后续决策链会再判“缺 N 艘”重复购买
    time.sleep(0.8)
    _关闭招募页(context, _当前画面(context))
    return len(选中)

# ========== 动作：第二/三关战备舰队获取，不招募新潜艇，仅满编后升级重复潜艇 ==========
@AgentServer.custom_action("fill_subs")
@_安全动作
class FillSubs(CustomAction):
    """第二/三关战备舰队获取：不招募新潜艇；满6且副官 Lv.9 时只买重复潜艇升级。"""
    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        image = _当前画面(context)
        if _当前关 != "1" and _潜艇数来源 != "ocr":
            logger.info(
                f"第{_当前关}关：潜艇数来源为 {_潜艇数来源}（本次任务尚未在编队界面实测），"
                "不按缓存决定升级，关闭招募"
            )
            _关闭招募页(context, image)
        elif _决战潜艇已满:
            if not _也许花点数(context, image):
                logger.info(f"第{_当前关}关：编队已满6只，不招募新潜艇，关闭招募")
                _关闭招募页(context, _当前画面(context))
        elif _当前关 != "1":
            logger.info(
                f"第{_当前关}关：编队仅 {_决战潜艇数} 只（或未知），按规则不招募新潜艇，关闭招募"
            )
            _关闭招募页(context, image)
        else:
            logger.info(f"战备舰队获取：编队仅 {_决战潜艇数} 只（或未知），优先招募潜艇补满")
            招募数 = _补满潜艇(context)
            if not 招募数:
                _关闭招募页(context, _当前画面(context))
        后续 = "决战决策4" if _当前关 == "3" else "决战决策3"
        context.override_next(argv.node_name, [后续])
        return True

# ========== 动作26：编队已满6只潜艇时跳过第二关开局招募 ==========
@AgentServer.custom_action("skip_recruit_if_full")
@_安全动作
class SkipRecruitIfFull(CustomAction):
    """第二/三关开局不招募新潜艇：关闭招募弹窗进入决策。

    满 6 只且副官 Lv.9 时允许买入重复潜艇升级（无升级卡时刷新一次）。
    custom_action_param:
    { "force": true }  # 第二关/第三关开局：不招募新潜艇
    """
    def run(self, context: Context, argv: CustomAction.RunArg) -> bool:
        global _决战潜艇已满, _第二关紫貂已用, _当前关, _副官等级
        param = _取param(argv)
        强制跳过 = bool(param.get("force", False))
        if "第三关" in argv.node_name:
            _当前关 = "3"
        elif "第二关" in argv.node_name:
            _当前关 = "2"
        if not 强制跳过 and not _决战潜艇已满:
            logger.info("第二关开局：编队未满6只潜艇，按正常招募")
            context.override_next(argv.node_name, ["决战随机招募"])
            return True
        if 强制跳过:
            _第二关紫貂已用 = False
            # 第二/三关不招募新潜艇；数量未知或未满也只记录，不再调用 _补满潜艇
            if not _决战潜艇已满:
                数量描述 = f"{_决战潜艇数} 只" if _决战潜艇数 > 0 else "数量未知"
                logger.info(f"第{_当前关}关开局：编队{数量描述}，按规则不招募新潜艇，跳过补满")
        image = _当前画面(context)
        # 续打/重启后第2/3关开局时，磁盘缓存可能已被手动操作改变；
        # 必须等编队界面 OCR 实测一次（来源 ocr）后才按数量决定是否花点数升级
        数量可信 = (not 强制跳过) or (_潜艇数来源 == "ocr")
        if not 数量可信:
            logger.info(
                f"第{_当前关}关开局：潜艇数来源为 {_潜艇数来源}（本次任务尚未在编队界面实测），"
                "不按缓存决定买升级，先关闭招募"
            )
        # 满 6 只 + 副官 Lv.9：点数统一走 _也许花点数 升级潜艇，否则关闭招募
        if 数量可信 and _也许花点数(context, image):
            logger.info(f"第{_当前关}关开局：副官 Lv.{_副官等级}，已用点数升级潜艇")
        else:
            box = _识别框(context.run_recognition("关闭招募", image))
            if box:
                _点击框(context, box)
                数量描述 = f"{_决战潜艇数} 只" if _决战潜艇数 > 0 else "数量未知"
                logger.info(f"第{_当前关}关开局：编队{数量描述}，关闭招募")
            else:
                logger.warning(f"第{_当前关}关开局：未找到关闭按钮，直接继续")
            time.sleep(1.0)
        # 第三关进入第三关的决策链，第二关进入第二关的决策链
        后续 = "决战决策4" if _当前关 == "3" else "决战决策3"
        context.override_next(argv.node_name, [后续])
        return True
