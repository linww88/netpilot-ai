"""网络分析与故障排错模块

背景（用户反馈的错误结论）：
    S1 的 VLAN 配置实际是成功的（已 `vlan batch 2 3`、G0/0/1 为 trunk 且允许 vlan 2/3 通过），
    但故障分析却输出「S1 的 VLAN 配置未成功……仅存在默认 Vlanif1 接口……」

根因：
    旧版诊断只采集 `display ip routing-table` 与 `display ip interface brief` 两条 **三层** 命令。
    VLAN 属于二层配置，且 S1 没给这些 VLAN 配 IP，`display ip interface brief` 里根本不会出现
    它们 —— 模型把「输出里没看到」直接当成「设备上没有」，即典型的
    「证据缺失 = 否定证据」谬误。

修复分三层：
1. 采集层：按故障描述动态补齐二层/协议命令（display vlan / display port vlan /
   display interface brief / display current-configuration 等），并在提示词里声明每条命令
   的覆盖范围（哪条能证明什么、哪条天生看不到二层）。
2. 解析层：由程序把回显确定性地解析成「关键事实」（哪些 VLAN 存在、端口链路类型与允许
   列表、接口状态、配置命令行），模型只基于事实归因，不再靠上下文猜。
3. 提示词层：禁止「未采集 = 未配置」；强制输出证据缺口与置信度；要求尊重用户给定的前提
   （例如「不考虑 Vlanif 接口的配置」）。
"""
import json
import logging
import re
from typing import Any, Dict, List, Optional, Tuple

from .llm_client import LLMClient, LLMUnavailableError
from ..utils.prompt_loader import load_prompt

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# 采集命令与覆盖范围
# ---------------------------------------------------------------------------

#: 每条命令「能证明什么」。会随提示词一起交给模型，避免它把某个维度的缺席
#: 误解成设备上没有配置。
COMMAND_PURPOSE: Dict[str, str] = {
    "display vlan": "二层证据：已创建的 VLAN 列表及每个 VLAN 加入的端口（Ports 列为空=该 VLAN 已创建但无端口加入）",
    "display port vlan": "二层证据：各端口链路类型（access/trunk/hybrid）、PVID、Trunk 允许通过的 VLAN 列表",
    "display interface brief": "物理证据：各接口物理/协议状态（含管理口、空闲口）",
    "display ip interface brief": "三层证据：**仅列出配置了 IP 的三层接口**；未配 IP 的 VLAN/端口不会出现在这里",
    "display ip routing-table": "三层证据：路由表内容",
    "display current-configuration": "配置证据：设备当前完整配置（含 sysname、vlan batch、port link-type、ip address、wlan 视图等命令行）",
    "display version": "设备信息：设备型号、VRP 软件版本与运行时间（用于回答设备名称/型号/版本类问题）",
    # 路由协议：路由表只能证明“有没有路由”，不能证明“协议进程/邻居/网段宣告是否正常”
    "display ospf brief": "协议证据：OSPF 进程、Router ID、区域与邻居概览",
    "display ospf peer brief": "协议证据：OSPF 邻居状态（Full/Init/ExStart/2-Way 等）",
    "display ospf interface": "协议证据：OSPF 接口、区域、Cost、DR/BDR 与状态",
    "display ospf error": "协议证据：OSPF 错误统计与异常事件",
    "display ospfv3 peer brief": "协议证据：OSPFv3 IPv6 邻居状态",
    "display ospfv3 interface": "协议证据：OSPFv3 接口与区域状态",
    "display bgp peer": "协议证据：BGP 邻居及 TCP/FSM 状态",
    "display bgp ipv4 peer": "协议证据：BGP IPv4 邻居 Established 状态与地址族能力",
    "display bgp routing-table": "协议证据：BGP 路由及下一跳是否有效",
    "display rip": "协议证据：RIP 进程、版本、接口与路由学习情况",
    "display isis peer": "协议证据：IS-IS 邻接关系状态",
    "display isis route": "协议证据：IS-IS 路由",
    "display isis brief": "协议证据：IS-IS 进程与级别",
    "display isis interface": "协议证据：IS-IS 接口状态与邻接",
    "display vrrp": "可靠性证据：VRRP 备份组 Master/Backup 状态",
    "display standby brief": "可靠性证据：VRRP/HSRP 备份组状态（不同 VRP 平台命令）",
    "display ipv6 interface brief": "IPv6 证据：IPv6 接口地址与链路状态（不同于 IPv4 接口视图）",
    "display ipv6 routing-table": "IPv6 证据：IPv6 路由表",
    "display lldp neighbor brief": "邻居发现证据：仅能发现 LLDP 邻居，不能证明动态路由邻接",
    "display dhcp server statistics": "服务证据：DHCP 服务端分配统计",
    "display dhcp relay statistics": "服务证据：DHCP 中继统计（无线终端自动获取地址）",
    "display acl all": "策略证据：ACL 与规则配置",
    "display stp brief": "二层证据：生成树端口角色与状态",
    "display mac-address": "二层证据：MAC 地址表",
    "display arp": "三层证据：ARP 表",
    # WLAN：SSID/VAP/安全模板存在不等于 AP 上线或终端可接入，必须分层采集
    "display wlan ac": "无线证据：AC 角色、WLAN 功能与全局状态",
    "display ap all": "无线证据：AP 清单与 online/offline/download/fault 运行状态",
    "display ap-group all": "无线证据：AP 组与 VAP 绑定关系",
    "display ssid all": "无线证据：SSID 模板是否存在",
    "display vap-profile all": "无线证据：VAP 模板与 SSID/业务 VLAN 引用关系",
    "display security-profile all": "无线证据：安全模板与认证策略",
    "display traffic-profile all": "无线证据：流量模板与限速配置",
    "display station all": "无线证据：终端上线状态与关联数量",
    "display capwap client brief": "无线证据：AP 与 AC 的 CAPWAP 隧道状态",
    "display radio all": "无线证据：AP 射频状态与信道",
}

#: 每次诊断都采集的基础命令（覆盖二层存在性 + 端口归属 + 物理状态 + 三层状态）
BASE_COLLECT_COMMANDS: List[str] = [
    "display vlan",
    "display port vlan",
    "display interface brief",
    "display ip interface brief",
    "display ip routing-table",
]

#: 故障域 → (命中任一关键词即追加的命令)。协议专用命令只在对应协议被提及时采集，
#: 避免把“BGP 邻居异常”错误地带成“OSPF 邻居异常”的单视角证据。
#: WLAN 分层采集命令（模板存在性、AP 在线、CAPWAP、射频、终端关联）
WLAN_COLLECT_COMMANDS: List[str] = [
    "display wlan ac", "display ap all", "display ap-group all",
    "display ssid all", "display vap-profile all", "display security-profile all",
    "display traffic-profile all", "display station all",
    "display capwap client brief", "display radio all",
]

PROTOCOL_COMMAND_GROUPS: List[Tuple[Tuple[str, ...], List[str]]] = [
    (("ospfv3", "ospf v3", "ospfv3", "ipv6 ospf"), [
        "display ospfv3 peer brief", "display ospfv3 interface",
    ]),
    (("ospf",), [
        "display ospf brief", "display ospf peer brief",
        "display ospf interface", "display ospf error",
    ]),
    (("bgp", "边界网关", "as号", "as 号", "自治系统"), [
        "display bgp peer", "display bgp ipv4 peer", "display bgp routing-table",
    ]),
    (("rip",), ["display rip"]),
    (("isis", "is-is", "中间系统"), [
        "display isis peer", "display isis route", "display isis brief",
        "display isis interface",
    ]),
    (("vrrp", "standby", "双机热备", "网关冗余"), [
        "display vrrp", "display standby brief",
    ]),
    (("dhcp", "自动获取地址", "自动获得地址", "ip地址获取"), [
        "display dhcp server statistics", "display dhcp relay statistics",
    ]),
    (("acl", "访问控制", "策略"), ["display acl all"]),
    (("wlan", "wifi", "wi-fi", "ssid", "无线", "无线网", "瘦ap", "fatap",
      "vap", "capwap", "ap上线", "ap离线", "终端上线", "终端关联"), WLAN_COLLECT_COMMANDS),
]

#: WLAN 关键词里单独使用 AP/AC 时容易误命中英文单词，因此仅在强上下文下追加。
#: 单独的 AC/AP（如「ac的名字」「AC1的基本配置」「AP状态」）也要识别为无线设备，
#: 但用字母边界排除 mac / acl / access / capwap 等误命中。
_WLAN_STRONG_RE = re.compile(
    r"(?:无线|wlan|wifi|wi-fi|ssid|vap|capwap|射频|瘦ap|fatap|终端上线|ap(?:上线|离线|状态|组)"
    r"|(?<![A-Za-z])(?:ac|ap)(?![A-Za-z]))",
    re.I,
)

CONDITIONAL_COMMANDS: List[Tuple[str, Tuple[str, ...]]] = [
    (
        "display version",
        ("版本", "型号", "基本信息", "基本配置", "设备名", "设备名称", "名字", "名称",
         "sysname", "主机名", "什么设备", "哪款"),
    ),
    (
        "display current-configuration",
        ("配置", "未生效", "不生效", "是否成功", "是否生效", "vlan", "trunk", "access",
         "hybrid", "单臂", "dot1q", "子接口", "acl", "策略", "路由", "ospf", "bgp",
         "rip", "isis", "vrrp", "wlan", "wifi", "wi-fi", "ssid", "vap", "capwap",
         "无线", "终端上线", "静态路由", "默认路由", "邻居", "基本", "名字", "名称",
         "sysname", "主机名"),
    ),
    ("display stp brief", ("stp", "生成树", "环路", "震荡")),
    ("display mac-address", ("mac", "mac地址", "地址表")),
    ("display arp", ("arp",)),
    ("display lldp neighbor brief", ("lldp", "链路层发现")),
    ("display ipv6 interface brief", ("ipv6", "ipv6地址", "ipv6接口")),
    ("display ipv6 routing-table", ("ipv6路由", "ipv6路由表")),
]


def build_collect_commands(fault_description: str) -> List[str]:
    """按故障域挑选采集命令。

    VLAN 用二层视角、路由协议用协议视角、WLAN 用 AC/AP/模板/终端四层视角。
    路由表/接口 UP 不能替代协议邻居状态；SSID 模板存在也不能替代 AP 上线/终端关联状态。
    """
    text = (fault_description or "").lower()
    commands = list(BASE_COLLECT_COMMANDS)
    for cmd, keywords in CONDITIONAL_COMMANDS:
        if cmd not in commands and any(kw.lower() in text for kw in keywords):
            commands.append(cmd)
    for keywords, group in PROTOCOL_COMMAND_GROUPS:
        if keywords == ("ospf",) and any(x in text for x in ("ospfv3", "ospf v3", "ospfv3", "ipv6 ospf")):
            continue  # OSPFv3 不要再混入 IPv4 OSPF 视角
        if any(kw.lower() in text for kw in keywords):
            for cmd in group:
                if cmd not in commands:
                    commands.append(cmd)
    if _WLAN_STRONG_RE.search(text):
        for cmd in WLAN_COLLECT_COMMANDS:
            if cmd not in commands:
                commands.append(cmd)
    # 仅写“邻居/邻接”而未说明协议时，保留多视角；明确写了 BGP/OSPF 时不要乱拉其它协议。
    explicit_protocol = any(kw in text for kw in ("ospf", "bgp", "rip", "isis", "lldp", "capwap"))
    if ("邻居" in text or "邻接" in text) and not explicit_protocol:
        for cmd in ("display ospf peer brief", "display bgp peer",
                    "display isis peer", "display lldp neighbor brief"):
            if cmd not in commands:
                commands.append(cmd)
    if "ipv6" in text and any(kw in text for kw in ("路由", "邻居", "邻接", "ospf", "静态", "默认")):
        if "display ipv6 routing-table" not in commands:
            commands.append("display ipv6 routing-table")
    return commands


# ---------------------------------------------------------------------------
# 问题类型判定（避免把「信息查询」硬套成故障结论）
# ---------------------------------------------------------------------------

QUESTION_FAULT = "fault"
QUESTION_CONFIG_CHECK = "config_check"
QUESTION_INFO = "info_query"

INFO_CONCLUSION = "信息查询（非故障判断）"
INFO_RISK = "未评估"

#: 「配置是否成功 / 是否生效」类是非题
_CONFIG_CHECK_HINTS = (
    "是否成功", "是否生效", "是否配置", "配置成功吗", "配置成功么", "配置对吗",
    "配置对不对", "配置是否正确", "有没有配置", "有没配置", "是否完成",
    "是否已配置", "是否已经配置", "配置是否", "是否正常", "是否可用",
    "是否生效", "有没有生效", "是否ok", "是否 ok",
)

#: 明确的故障症状词。避免用单字（如「断」「错」「不能」）以防误伤
#: 「判断」「能不能帮我看看」这类正常问法。
_FAULT_HINTS = (
    "故障", "不通", "无法", "失败", "异常", "断开", "断连", "断网", "掉线", "离线",
    "超时", "丢包", "起不来", "未建立", "建立不起来", "不生效", "未生效", "不成功",
    "排错", "排查", "报错", "环路", "震荡", "冲突", "闪断", "原因", "为什么",
    "怎么回事", "卡住", "down", "idle", "active", "offline", "init", "exstart",
    "no route", "不是 established", "看不到路由", "学不到路由",
)

#: 信息查询 / 配置说明类问法
_INFO_HINTS = (
    "分析一下", "分析下", "介绍", "查看", "看一下", "看看", "是什么", "名字", "名称",
    "有哪些", "哪些", "多少", "列出", "告诉我", "解读", "说明", "基本配置", "基本信息",
    "配置情况", "配置内容", "配置是什么", "帮我了解", "简单介绍", "概况", "清单",
)


def classify_question(text: str) -> str:
    """判定用户问题属于：故障排查 / 配置是否成功 / 信息查询。

    背景：用户输入「ac的名字以及基本配置分析一下」时，这只是一个信息查询，
    没有任何故障症状；旧逻辑却强迫模型在「配置成功/配置失败/配置已写入但运行异常」
    里选一个，于是把空闲口 down 当成「运行异常」。
    """
    low = (text or "").lower().strip()
    if not low:
        return QUESTION_FAULT
    if any(h in low for h in _CONFIG_CHECK_HINTS):
        return QUESTION_CONFIG_CHECK
    if any(h in low for h in _FAULT_HINTS):
        return QUESTION_FAULT
    if any(h in low for h in _INFO_HINTS):
        return QUESTION_INFO
    return QUESTION_FAULT


def build_question_guidance(question_type: str) -> str:
    """按问题类型生成「结论口径」指引，注入提示词。"""
    if question_type == QUESTION_INFO:
        return (
            "【问题类型：信息查询 / 配置说明（不是故障排错）】\n"
            "用户只是想了解设备名称、型号、基本配置或当前状态，并没有报告任何故障。必须遵守：\n"
            f"- conclusion 固定写「{INFO_CONCLUSION}」，**不要**写「配置成功 / 配置失败 / "
            "配置已写入但运行异常」这类故障判定；\n"
            f"- risk_level 固定写「{INFO_RISK}」；\n"
            "- analysis 先直接回答用户所问的内容（例如「设备名称是 AC1」并列出型号、管理地址、"
            "VLAN/接口/WLAN 等基本配置要点），再补充说明；\n"
            "- 空闲/未接线端口 down、路由表为空、未采集到某个维度都**不是异常**，"
            "不得据此写「运行异常」；\n"
            "- 如发现值得注意的缺失或建议，写进 suggestions 作为优化建议，不要升级为故障结论。"
        )
    if question_type == QUESTION_CONFIG_CHECK:
        return (
            "【问题类型：配置是否成功（是非题）】\n"
            "必须给出明确判定，conclusion 只能是「配置成功 / 配置失败 / 配置已写入但运行异常 / "
            "证据不足无法判断」之一：\n"
            "- 被问到的配置维度在证据中成立 → 配置成功；\n"
            "- 只有明确否定证据（如 current-configuration 无对应命令、display vlan 的完整 VLAN 表"
            "里没有该 VLAN）才可判「配置失败」；\n"
            "- 配置已写入但协议邻居/AP/终端等运行态证据显示异常时，才写「配置已写入但运行异常」；\n"
            "- 证据不足 → 证据不足无法判断。不得因某命令未采集或空闲口 down 判失败。\n"
            "- 与所问配置无关的维度（例如用户说「不考虑 Vlanif」）不得写入结论。"
        )
    return (
        "【问题类型：故障排查】\n"
        "conclusion 只能是「存在故障 / 配置已写入但运行异常 / 运行正常未发现异常 / 证据不足无法判断」之一：\n"
        "- 「配置已写入但运行异常」必须有**与用户问题相关的运行态证据**（协议邻居未建立、AP 离线、"
        "接口协议 down 导致业务不通等），并指出异常点；\n"
        "- 空闲/未接线端口 down、管理口 down、路由表为空、某个维度未采集，都不能单独推出「运行异常」；\n"
        "- 配置缺失或错误导致故障时写「配置失败」或「存在故障」，并在 suggestions 给出修复步骤。"
    )


def build_collect_manifest(commands: List[str], device_outputs: Optional[Dict[str, Any]] = None) -> str:
    """生成「本次采集了什么 / 各自能证明什么 / 哪里看不到」的说明块。"""
    lines: List[str] = []
    for cmd in commands:
        lines.append(f"- `{cmd}` —— {COMMAND_PURPOSE.get(cmd, '设备回显')}")
    lines.append("")
    lines.append("采集边界（务必遵守）：")
    lines.append("- `display ip interface brief` 只显示已配置 IP 的三层接口；"
                 "未配 IP 的 VLAN 与二层端口不会出现在其中，"
                 "**不能**用它推断「VLAN 不存在」或「VLAN 未配置」。"
                 "反过来，某个接口（如 Vlanif10）没出现在该清单里，也**不能**推断它 down/"
                 "不存在；接口物理与协议状态必须看 `display interface brief` 或 "
                 "`display interface <接口名>`。")
    lines.append("- VLAN 是否存在看 `display vlan`；端口属于哪个 VLAN、是否 Trunk 看 "
                 "`display port vlan`；配置是否真的写入看 `display current-configuration`。")
    lines.append("- 路由表只有条目，不代表路由协议健康；OSPF/BGP/RIP/IS-IS 必须同时看"
                 "协议进程/邻居/接口/错误或学习路由，不能把『路由表里没有』直接等同于"
                 "『协议未配置』。")
    lines.append("- WLAN 必须分层：AC 全局 → AP/CAPWAP 在线 → AP 组与 VAP 引用 → "
                 "SSID/安全模板 → 终端关联。只有 SSID 模板不能证明 AP 已上线或终端可接入；"
                 "AP 离线也不能反证 SSID/VAP 模板不存在。")
    if device_outputs:
        empty = [f"{dev}:`{cmd}`" for dev, res in device_outputs.items()
                 for cmd, out in (res or {}).items() if not out]
        if empty:
            lines.append("- 以下采集项回显为空/执行失败：" + "、".join(empty[:20]) +
                         "（属于「未采集到」，不得当作「未配置」）")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# 回显解析（确定性事实）
# ---------------------------------------------------------------------------

_STATUS = r"(?:\*?up|\*?down|#down|administratively\s+down|inactive|dormant)"

_VLAN_ROW = re.compile(r"^\s*(\d{1,4})\s+(common|super)\b\s*(.*)$", re.I)
_PORT_VLAN_ROW = re.compile(
    r"^\s*((?:X?GigabitEthernet|10GE|40GE|GE|XGE|Ethernet|Eth)\s*[\d/\.:]+)\s+"
    r"(access|trunk|hybrid)\s+(\d{1,4})\s*(.*)$",
    re.I,
)
_INTF_ROW = re.compile(
    r"^\s*([A-Za-z][\w/\-\.]*?)\s+(" + _STATUS + r")\s+(" + _STATUS + r")\b", re.I
)
_IP_INTF_ROW = re.compile(
    r"^\s*([A-Za-z][\w/\-\.]*?)\s+(\S+)\s+(" + _STATUS + r")\s+(" + _STATUS + r")\b", re.I
)
_IP_INTF_HDR = re.compile(r"Interface\s+IP\s+Address", re.I)


def _collapse(text: str, limit: int = 160) -> str:
    s = re.sub(r"\s+", " ", (text or "").strip())
    return s if len(s) <= limit else s[:limit] + "…"


def _clip(items: List[str], limit: int = 16) -> str:
    if len(items) <= limit:
        return "，".join(items)
    return "，".join(items[:limit]) + f"，…（共 {len(items)} 项）"


def parse_vlan_table(text: Optional[str]) -> Tuple[Optional[int], Dict[int, str]]:
    """解析 `display vlan`：返回 (VLAN 总数, {vid: 端口列表字符串})。"""
    if not text:
        return None, {}
    total: Optional[int] = None
    m = re.search(r"total number of vlans is\s*:?\s*(\d+)", text, re.I)
    if m:
        total = int(m.group(1))
    vlans: Dict[int, str] = {}
    for line in text.splitlines():
        m = _VLAN_ROW.match(line)
        if m:
            vlans[int(m.group(1))] = m.group(3).strip()
    return total, vlans


def parse_port_vlan(text: Optional[str]) -> Dict[str, Dict[str, str]]:
    """解析 `display port vlan`：{端口: {link_type, pvid, allow}}。"""
    result: Dict[str, Dict[str, str]] = {}
    if not text:
        return result
    for line in text.splitlines():
        m = _PORT_VLAN_ROW.match(line)
        if m:
            result[m.group(1)] = {
                "link_type": m.group(2).lower(),
                "pvid": m.group(3),
                "allow": m.group(4).strip() or "-",
            }
    return result


def parse_interface_brief(text: Optional[str]) -> Dict[str, Tuple[str, str]]:
    """解析 `display interface brief`：{接口: (物理状态, 协议状态)}。"""
    result: Dict[str, Tuple[str, str]] = {}
    if not text:
        return result
    for line in text.splitlines():
        if not line.strip() or line.lstrip().lower().startswith("interface"):
            continue
        m = _INTF_ROW.match(line)
        if m:
            result[m.group(1)] = (m.group(2), m.group(3))
    return result


def parse_ip_interface_brief(text: Optional[str]) -> Dict[str, Tuple[str, str, str]]:
    """解析 `display ip interface brief`：{接口: (IP/掩码, 物理, 协议)}。"""
    result: Dict[str, Tuple[str, str, str]] = {}
    if not text:
        return result
    for line in text.splitlines():
        if not line.strip() or _IP_INTF_HDR.search(line):
            continue
        m = _IP_INTF_ROW.match(line)
        if m:
            result[m.group(1)] = (m.group(2), m.group(3), m.group(4))
    return result


def parse_config_vlan_batch(text: Optional[str]) -> str:
    """提取 `vlan batch ...` 行（多条用 ; 连接）。"""
    found = [m.group(1).strip() for m in re.finditer(r"^\s*vlan batch\s+(.+)$", text or "", re.M)]
    return "; ".join(found)


def parse_config_blocks(text: Optional[str]) -> Dict[str, Dict[str, Any]]:
    """解析 `display current-configuration` 的 interface 块，提取关键命令。"""
    blocks: Dict[str, Dict[str, Any]] = {}
    if not text:
        return blocks
    cur: Optional[str] = None
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        m = re.match(r"^interface\s+(\S+)$", line, re.I)
        if m:
            cur = m.group(1)
            blocks.setdefault(cur, {"lines": []})
            continue
        if line.startswith("#") or line.lower() == "return":
            cur = None
            continue
        if cur:
            blocks[cur]["lines"].append(line)

    for blk in blocks.values():
        for ln in blk["lines"]:
            low = ln.lower()
            if low.startswith("port link-type"):
                blk["link_type"] = ln.split()[-1].lower()
            elif low.startswith("port trunk allow-pass vlan"):
                blk["trunk_allow"] = ln[len("port trunk allow-pass vlan"):].strip()
            elif low.startswith("port default vlan"):
                blk["default_vlan"] = ln.split()[-1]
            elif low.startswith("port hybrid") and "vlan" in low:
                blk.setdefault("hybrid", []).append(ln)
            elif low.startswith("ip address"):
                parts = ln.split()
                if len(parts) >= 3:
                    blk.setdefault("ip", []).append(" ".join(parts[2:]))
            elif low.startswith("dot1q termination vid"):
                blk["dot1q_vid"] = ln.split()[-1]
            elif low.startswith("arp broadcast enable"):
                blk["arp_broadcast"] = True
            elif low == "shutdown":
                blk["shutdown"] = True
    return blocks


# ---------------------------------------------------------------------------
# 路由协议 / WLAN 证据解析
# ---------------------------------------------------------------------------

#: current-configuration 中的视图标题。仅用于切分证据，不假设所有命令都存在。
_CONFIG_SECTION_RE = re.compile(
    r"^(?:interface\s+\S+|ospfv3(?:\s+\d+)?|ospf(?:\s+\d+)?|bgp(?:\s+\S+)?|"
    r"rip(?:\s+\d+)?|isis(?:\s+\d+)?|vrrp(?:\s+\S+)?|standby(?:\s+\S+)?|"
    r"wlan(?:\s+ac)?|ssid-profile\s+name\s+.+|vap-profile\s+name\s+.+|"
    r"security-profile\s+name\s+.+|traffic-profile\s+name\s+.+|"
    r"ap-group\s+name\s+.+|ap\s+name\s+.+|vlan\s+\d+)\s*$",
    re.I,
)

_OSPF_PEER_ROW = re.compile(
    r"^\s*((?:\d+\.){3}\d+)\s+(\S+)\s+((?:\d+\.){3}\d+)\s+"
    r"(Full|2-Way|Init|ExStart|Exchange|Loading|Down)\b", re.I
)
_BGP_PEER_ROW = re.compile(
    r"^\s*((?:\d+\.){3}\d+)\s+(\d+)\s+.*?\b"
    r"(Established|Active|Idle|Connect|OpenSent|OpenConfirm)\b", re.I
)
_STATE_TOKEN_RE = re.compile(
    r"\b(Established|Active|Idle|Connect|OpenSent|OpenConfirm|Full|2-Way|Init|"
    r"ExStart|Exchange|Loading|Down|Master|Backup|Initialize|online|offline|download|"
    r"fault|normal|commit|inactive)\b", re.I
)


def parse_config_sections(text: Optional[str]) -> Dict[str, List[str]]:
    """按视图标题切分配置，保留协议/WLAN 视图内的有效命令行。

    与 `parse_config_blocks` 不同，这里不要求每个视图都有 `#` 分隔，兼容不同 VRP 版本。
    """
    sections: Dict[str, List[str]] = {"__global__": []}
    cur = "__global__"
    if not text:
        return sections
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        if line.startswith("#") or line.lower() == "return":
            cur = "__global__"
            continue
        if _CONFIG_SECTION_RE.match(line):
            cur = line
            sections.setdefault(cur, [])
        else:
            sections[cur].append(line)
    return {k: v for k, v in sections.items() if v or k != "__global__"}


def parse_ospf_peers(text: Optional[str]) -> Dict[str, List[str]]:
    """解析 OSPF/OSPFv3 邻居表，保留邻居 ID、接口和 FSM 状态。"""
    peers: List[str] = []
    for line in (text or "").splitlines():
        m = _OSPF_PEER_ROW.match(line)
        if m:
            peers.append(f"Area={m.group(1)} {m.group(2)} RouterID={m.group(3)} State={m.group(4)}")
    return {"peers": peers, "states": _state_counts(text), "totals": _table_totals(text)}


def parse_bgp_peers(text: Optional[str]) -> Dict[str, List[str]]:
    """解析 BGP 邻居表，保留对端地址、AS 与 FSM 状态。"""
    peers: List[str] = []
    for line in (text or "").splitlines():
        m = _BGP_PEER_ROW.match(line)
        if m:
            peers.append(f"{m.group(1)} AS{m.group(2)} State={m.group(3)}")
    return {"peers": peers, "states": _state_counts(text), "totals": _table_totals(text)}


def _table_totals(text: Optional[str]) -> List[int]:
    return [int(m.group(1)) for m in re.finditer(
        r"^\s*(?:Total|Total number[^:：]*)\s*[:：]\s*(\d+)\s*$", text or "", re.I | re.M)]


def _state_counts(text: Optional[str]) -> Dict[str, int]:
    counts: Dict[str, int] = {}
    for m in _STATE_TOKEN_RE.finditer(text or ""):
        key = m.group(1).lower()
        counts[key] = counts.get(key, 0) + 1
    return counts


def _format_states(counts: Dict[str, int]) -> str:
    return "、".join(f"{key}={count}" for key, count in sorted(counts.items()))


def parse_wlan_runtime(text: Optional[str]) -> Dict[str, Any]:
    """从 WLAN 运行态回显提取状态计数与总数。

    解析不到时返回空 dict，调用方只能给“原始摘要”，不能断言 AP/终端数量为零。
    只有明确的 Total: 0 才是可靠的数量证据。
    """
    result: Dict[str, Any] = {}
    if not text:
        return result
    states = _state_counts(text)
    if states:
        result["states"] = states
    totals: List[int] = []
    for m in re.finditer(r"^\s*(?:Total|Total number[^:：]*)\s*[:：]\s*(\d+)\s*$",
                         text, re.I | re.M):
        totals.append(int(m.group(1)))
    if totals:
        result["totals"] = totals
    return result


def parse_version_facts(text: Optional[str]) -> List[str]:
    """从 `display version` 提取设备型号与 VRP 版本（信息查询类问题常用）。"""
    facts: List[str] = []
    if not text:
        return facts
    m = re.search(r"VRP\s*\(R\)\s*software,\s*Version\s+([^\s]+)", text, re.I)
    if m:
        facts.append(f"VRP 软件版本：{m.group(1)}")
    m = re.search(r"^\s*Huawei\s+(\S+)\s+uptime", text, re.I | re.M)
    if m:
        facts.append(f"设备型号/产品：{m.group(1)}")
    return facts


def parse_config_protocol_wlan_facts(text: Optional[str]) -> List[str]:
    """从当前配置提取协议与 WLAN 配置证据（只陈述实际存在的命令行）。"""
    sections = parse_config_sections(text)
    facts: List[str] = []
    if not sections:
        return facts

    for heading, lines in sections.items():
        if heading == "__global__":
            continue
        low = heading.lower()
        if low.startswith(("ospf", "bgp", "rip", "isis", "vrrp", "standby")):
            important = [ln for ln in lines if re.match(
                r"^(?:router id|area\s|network\s|peer\s|ipv4-family|import-route|"
                r"version\s|undo summary|network-entity|is-level|virtual-ip|priority|"
                r"preempt|track\s|silent-interface)", ln, re.I)]
            if important:
                facts.append(f"配置视图 `{heading}`：" + "；".join(important[:20]))
        elif low.startswith(("wlan", "ssid-profile", "vap-profile", "security-profile",
                             "traffic-profile", "ap-group", "ap name")):
            if lines:
                facts.append(f"无线配置视图 `{heading}`：" + "；".join(lines[:20]))

    global_lines = sections.get("__global__", [])
    static_routes = [ln for ln in global_lines if re.match(
        r"^ipv?6?\s+route-static\s", ln, re.I)]
    if static_routes:
        facts.append("静态路由配置：" + "；".join(static_routes[:20]))
    return facts


def _protocol_runtime_facts(res: Dict[str, Optional[str]]) -> List[str]:
    """协议运行态事实（与配置存在性分开，避免跨层推断）。"""
    facts: List[str] = []
    for cmd, out in res.items():
        if not out:
            continue
        low = cmd.lower()
        if low.startswith("display ospf") and "peer" in low:
            parsed = parse_ospf_peers(out)
            if parsed["peers"]:
                facts.append(f"`{cmd}` 邻居：" + _clip(parsed["peers"], 12))
            if parsed.get("totals"):
                facts.append(f"`{cmd}` 邻居总数：" + ",".join(str(n) for n in parsed["totals"]))
            if parsed["states"]:
                facts.append(f"`{cmd}` 状态计数：{_format_states(parsed['states'])}")
        elif low.startswith("display bgp") and "peer" in low:
            parsed = parse_bgp_peers(out)
            if parsed["peers"]:
                facts.append(f"`{cmd}` 邻居：" + _clip(parsed["peers"], 12))
            if parsed.get("totals"):
                facts.append(f"`{cmd}` 邻居总数：" + ",".join(str(n) for n in parsed["totals"]))
            if parsed["states"]:
                facts.append(f"`{cmd}` 状态计数：{_format_states(parsed['states'])}")
        elif low.startswith(("display rip", "display isis", "display vrrp", "display standby")):
            states = _state_counts(out)
            if states:
                facts.append(f"`{cmd}` 状态计数：{_format_states(states)}")
            # 未解析出状态时保留短摘要，供模型读取，但不做否定断言
            if not states:
                facts.append(f"`{cmd}` 原始摘要：{_collapse(out, 320)}")
        elif low.startswith("display ipv6 routing-table"):
            n = len(re.findall(r"^\s*[0-9A-Fa-f:]+/\d+", out, re.M))
            facts.append(f"`{cmd}` 解析：共 {n} 条 IPv6 路由")
        elif low.startswith(("display ip routing-table", "display bgp routing-table")):
            n = len(re.findall(r"^\s*(?:\*>\s*)?(?:\d{1,3}\.){3}\d{1,3}/\d+", out, re.M))
            totals = _table_totals(out)
            facts.append(f"`{cmd}` 解析：共 {n} 条路由" +
                         (f"；设备报告总数={','.join(str(x) for x in totals)}" if totals else ""))
    return facts


def _wlan_runtime_facts(res: Dict[str, Optional[str]]) -> List[str]:
    facts: List[str] = []
    for cmd, out in res.items():
        if not out:
            continue
        low = cmd.lower()
        if not low.startswith(("display ap", "display station", "display capwap",
                               "display radio", "display ssid", "display vap-profile",
                               "display security-profile", "display traffic-profile",
                               "display ap-group", "display wlan")):
            continue
        if low.startswith("display wlan ac"):
            ac_info = [m.group(0).strip() for m in re.finditer(
                r"(?:AC\s*name|AC\s*ID)\s*[:：]\s*\S+", out, re.I)]
            if ac_info:
                facts.append(f"`{cmd}`：" + "；".join(ac_info[:6]))
            else:
                facts.append(f"`{cmd}` 原始摘要：{_collapse(out, 320)}")
            continue
        parsed = parse_wlan_runtime(out)
        details: List[str] = []
        if parsed.get("totals"):
            details.append("总数=" + ",".join(str(n) for n in parsed["totals"]))
        if parsed.get("states"):
            details.append("状态关键词计数：" + _format_states(parsed["states"]))
        if details:
            facts.append(f"`{cmd}`：" + "；".join(details))
        else:
            facts.append(f"`{cmd}` 未识别出结构化状态行，原始摘要：{_collapse(out, 320)}")
    return facts


def _is_mgmt_interface(name: str) -> bool:
    """管理口 / 空接口：其 down 状态与业务转发无关，不能当故障判据。"""
    upper = name.upper()
    return upper.startswith(("METH", "NULL", "LOOP"))


#: 设备不认识该命令时的典型回显（路由器上执行 display vlan 就会这样）。
#: 必须与「命令没配」区分开：这只是"没有这个视角"，不是"没有这个配置"。
_UNSUPPORTED_HINTS = (
    "unrecognized command",
    "wrong parameter",
    "incomplete command",
    "too many parameters",
    "permission denied",
    "error:",
)


def _is_unsupported(out: Optional[str]) -> bool:
    """回显是否为「命令不支持/参数错误」这类短错误信息。"""
    low = (out or "").lower()
    if len(low) > 400:  # 正常回显（尤其配置）可能很长，不参与误判
        return False
    return any(h in low for h in _UNSUPPORTED_HINTS)


def summarize_device(
    dev: str,
    res: Dict[str, Optional[str]],
    expected: Optional[List[str]] = None,
) -> Tuple[List[str], List[str]]:
    """把单台设备的回显解析成 (关键事实, 证据缺口)。

    expected 指定「本次应该采集到的命令」：凡是没出现在 res 里的命令，
    都会被记成证据缺口，避免「根本没执行这条命令」被误读为「该配置不存在」。
    """
    res = res or {}
    expected = list(expected or BASE_COLLECT_COMMANDS)
    facts: List[str] = []
    gaps: List[str] = []

    vlan_out = res.get("display vlan")
    port_out = res.get("display port vlan")
    intf_out = res.get("display interface brief")
    ip_out = res.get("display ip interface brief")
    conf_out = res.get("display current-configuration")

    # 命令不被支持（典型：路由器上执行 display vlan）——单独记为「无此视角」，
    # 既不算事实，也不能被解读成「未配置」。
    unsupported = [cmd for cmd, out in res.items() if out and _is_unsupported(out)]
    for cmd in unsupported:
        gaps.append(f"`{cmd}` 该设备不支持/参数不被接受（设备角色或 VRP 版本不同）—— "
                    "该维度没有证据，不能据此判断相关配置是否存在或协议/无线业务是否正常")
    if "display vlan" in unsupported:
        vlan_out = None
    if "display port vlan" in unsupported:
        port_out = None
    if "display interface brief" in unsupported:
        intf_out = None
    if "display ip interface brief" in unsupported:
        ip_out = None
    if "display current-configuration" in unsupported:
        conf_out = None
    # 协议/WLAN 命令较多，统一剔除“不支持”的错误回显，避免错误文本参与状态计数。
    res = {cmd: (None if cmd in unsupported else out) for cmd, out in res.items()}

    # ---- 二层：VLAN 是否存在、端口归属 ----
    total, vlans = parse_vlan_table(vlan_out)
    if vlans:
        items = []
        for vid in sorted(vlans):
            ports = vlans[vid]
            items.append(f"VLAN {vid}（端口：{_collapse(ports, 110)}）" if ports
                         else f"VLAN {vid}（已创建，无端口加入）")
        tail = f"；VLAN 总数 {total}" if total is not None else ""
        facts.append("`display vlan` 解析：已创建 " + "，".join(items) + tail)
    elif vlan_out:
        facts.append("`display vlan` 回显未解析到 VLAN 行，原始片段：" + _collapse(vlan_out, 200))

    pv = parse_port_vlan(port_out)
    if pv:
        entries = [f"{name}=链路类型 {info['link_type']}、PVID {info['pvid']}、允许 VLAN {info['allow']}"
                   for name, info in pv.items()]
        facts.append("`display port vlan` 解析：" + _clip(entries))
    elif port_out:
        facts.append("`display port vlan` 回显未解析到端口行，原始片段：" + _collapse(port_out, 200))

    # ---- 物理状态（管理口单独标注，避免被误当判据）----
    ifs = parse_interface_brief(intf_out)
    if ifs:
        biz, mgmt = [], []
        for name, (phy, proto) in ifs.items():
            target = mgmt if _is_mgmt_interface(name) else biz
            target.append(f"{name}={phy}/{proto}")
        if biz:
            facts.append("`display interface brief` 业务接口状态：" + _clip(biz))
        if mgmt:
            facts.append("已标注的管理/空接口（与业务转发无关，不作故障判据）：" + _clip(mgmt, 6))
    elif intf_out:
        facts.append("`display interface brief` 回显未解析到接口行，原始片段：" + _collapse(intf_out, 200))

    # ---- 三层接口 ----
    ips = parse_ip_interface_brief(ip_out)
    if ips:
        entries = [f"{name}={addr}（{phy}/{proto}）" for name, (addr, phy, proto) in ips.items()]
        facts.append("`display ip interface brief`（只含已配 IP 的三层接口）：" + _clip(entries))
    elif ip_out:
        facts.append("`display ip interface brief` 回显未解析到接口行，原始片段：" + _collapse(ip_out, 200))
    if ip_out:
        facts.append("注意：`display ip interface brief` 只列出已配置 IP 的三层接口，"
                     "未列出的接口不能推断为 down 或不存在；接口状态以 `display interface brief` 为准。")

    # ---- 路由协议运行态：路由表/接口 UP 不能替代邻居与协议状态 ----
    facts.extend(_protocol_runtime_facts(res))

    # ---- WLAN 运行态：模板存在性、AP 在线、终端关联必须分开 ----
    facts.extend(_wlan_runtime_facts(res))

    # ---- 配置证据（唯一能直接证明「配置是否写入」）----
    if conf_out:
        sysname = re.search(r"^\s*sysname\s+(\S+)", conf_out, re.M)
        if sysname:
            facts.append(f"`display current-configuration` 中的设备名称（sysname）：{sysname.group(1)}")
        lines: List[str] = []
        batch = parse_config_vlan_batch(conf_out)
        if batch:
            lines.append(f"vlan batch {batch}")
        for name, blk in parse_config_blocks(conf_out).items():
            seg: List[str] = [name]
            if blk.get("link_type"):
                seg.append(f"link-type {blk['link_type']}")
            if blk.get("trunk_allow"):
                seg.append(f"allow-pass vlan {blk['trunk_allow']}")
            if blk.get("default_vlan"):
                seg.append(f"default vlan {blk['default_vlan']}")
            if blk.get("hybrid"):
                seg.append("; ".join(blk["hybrid"]))
            if blk.get("ip"):
                seg.append("ip " + ", ".join(blk["ip"]))
            if blk.get("dot1q_vid"):
                seg.append(f"dot1q vid {blk['dot1q_vid']}")
            if blk.get("arp_broadcast"):
                seg.append("arp broadcast enable")
            if blk.get("shutdown"):
                seg.append("shutdown")
            if len(seg) > 1:
                lines.append(" / ".join(seg))
        if lines:
            facts.append("`display current-configuration` 中的 VLAN/接口相关配置：" + "；".join(lines[:24]) +
                         ("；…" if len(lines) > 24 else ""))
        else:
            facts.append("`display current-configuration` 中未见任何 VLAN/接口相关命令行")
        protocol_wlan = parse_config_protocol_wlan_facts(conf_out)
        if protocol_wlan:
            facts.append("`display current-configuration` 中的路由协议/WLAN 配置：" + "；".join(protocol_wlan))
        elif any(k in " ".join(res.keys()).lower() for k in ("ospf", "bgp", "rip", "isis", "wlan", "ssid", "vap")):
            facts.append("`display current-configuration` 中未解析到路由协议/WLAN 配置命令行")

    # ---- 设备版本信息（名称/型号/版本类信息查询的补充证据）----
    version_out = res.get("display version")
    if version_out:
        vfacts = parse_version_facts(version_out)
        if vfacts:
            facts.append("`display version` 解析：" + "；".join(vfacts))

    # ---- 证据缺口：没执行 / 执行了但空回显，一律记为「未采集到」 ----
    for cmd in expected:
        if cmd not in res:
            gaps.append(f"`{cmd}` 本次未执行/未采集到 —— 该维度没有任何证据，不能据此判断「未配置」")
    for cmd, out in res.items():
        if not out and cmd not in unsupported:
            gaps.append(f"`{cmd}` 回显为空（执行失败或无输出）—— 不能据此判断「未配置」")

    return facts, gaps


def summarize_evidence(device_outputs: Dict[str, Any], commands: Optional[List[str]] = None) -> str:
    """把所有设备的确定性事实拼成提示词片段。"""
    if not device_outputs:
        return "（无设备输出）"
    blocks: List[str] = []
    for dev, res in device_outputs.items():
        facts, gaps = summarize_device(dev, res, expected=commands)
        lines = [f"设备 {dev}："]
        if facts:
            lines.append("  关键事实（由程序从回显中确定性解析，可信度最高）：")
            lines.extend(f"  - {f}" for f in facts)
        else:
            lines.append("  - 未能从回显中解析出任何事实（请仅依据原始回显谨慎判断）")
        if gaps:
            lines.append("  证据缺口：")
            lines.extend(f"  - {g}" for g in gaps)
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks)


def _dump_outputs(device_outputs: Dict[str, Any], limit: int = 2600) -> str:
    """序列化原始回显，过长时首尾保留并标注截断，控制提示词体积。"""
    trimmed: Dict[str, Dict[str, str]] = {}
    for dev, res in (device_outputs or {}).items():
        trimmed[dev] = {}
        for cmd, out in (res or {}).items():
            if not out:
                trimmed[dev][cmd] = "（空回显/未采集到）"
                continue
            text = str(out)
            if len(text) <= limit:
                trimmed[dev][cmd] = text
            else:
                head, tail = text[: int(limit * 0.7)], text[-int(limit * 0.3):]
                trimmed[dev][cmd] = (
                    head + f"\n…（中间省略 {len(text) - len(head) - len(tail)} 字符，"
                           f"原文共 {len(text)} 字符）…\n" + tail
                )
    return json.dumps(trimmed, ensure_ascii=False, indent=2)


class FaultDiagnosis:
    """分析故障并提供修复建议"""

    def __init__(self, llm_client: LLMClient):
        self.llm = llm_client

    def is_available(self) -> bool:
        """AI 分析能力是否可用（未配置 .env 时为 False）"""
        return bool(self.llm and self.llm.is_available())

    def diagnose(
        self,
        fault_description: str,
        device_outputs: Dict[str, Any],
        collect_commands: Optional[List[str]] = None,
    ) -> Dict[str, Any]:
        """诊断故障并返回结构化建议

        当 LLM 未配置时抛出 LLMUnavailableError（由 UI 提示配置 .env），
        其余异常（如网络/接口错误）仍返回结构化错误信息，保证界面不崩。
        """
        commands = collect_commands or build_collect_commands(fault_description)
        question_type = classify_question(fault_description)
        prompt_template = load_prompt("fault_diagnosis.txt")
        prompt = prompt_template.format(
            fault_description=fault_description,
            device_outputs=_dump_outputs(device_outputs),
            collect_manifest=build_collect_manifest(commands, device_outputs),
            evidence_facts=summarize_evidence(device_outputs, commands),
            question_guidance=build_question_guidance(question_type),
        )

        try:
            response = self.llm.invoke(prompt)
            result = self._normalize_result(self._extract_json(response), question_type)
            logger.info(f"Diagnosis result: {result}")
            return result
        except LLMUnavailableError:
            # 未配置 Key：向上抛出，交由 UI 给出配置引导
            raise
        except Exception as e:
            logger.error(f"Fault diagnosis failed: {e}")
            return {
                "analysis": "诊断过程发生错误，请检查日志",
                "conclusion": "",
                "confidence": "低",
                "suggestions": [],
                "risk_level": "Unknown",
            }

    def _extract_json(self, text: str) -> Dict:
        """从 LLM 回复中提取 JSON 诊断结果"""
        if not isinstance(text, str):
            return {"analysis": str(text), "suggestions": []}
        start = text.find('{')
        end = text.rfind('}') + 1
        if start != -1 and end > start:
            json_str = text[start:end]
            try:
                return json.loads(json_str)
            except json.JSONDecodeError:
                logger.warning(f"Failed to parse JSON from LLM response: {json_str[:200]}")

        # 兜底处理：如果没找到 JSON 或解析失败，将全文作为分析内容返回
        return {"analysis": text, "suggestions": [], "confidence": "低"}

    @staticmethod
    def _as_list(value: Any) -> List[str]:
        if not value:
            return []
        if isinstance(value, str):
            return [ln.strip() for ln in value.splitlines() if ln.strip()]
        if isinstance(value, (list, tuple)):
            out = []
            for item in value:
                if isinstance(item, str):
                    out.append(item.strip())
                elif isinstance(item, dict):
                    out.append(json.dumps(item, ensure_ascii=False))
                else:
                    out.append(str(item))
            return [x for x in out if x]
        return [str(value)]

    def _normalize_result(self, data: Any, question_type: str = QUESTION_FAULT) -> Dict[str, Any]:
        """统一结果字段，兼容新旧提示词/模型输出的差异。"""
        result: Dict[str, Any] = dict(data) if isinstance(data, dict) else {}
        analysis = result.get("analysis") or result.get("分析") or ""
        if isinstance(analysis, (dict, list)):
            analysis = json.dumps(analysis, ensure_ascii=False)
        result["analysis"] = str(analysis).strip() or "模型未返回分析内容"

        conclusion = result.get("conclusion") or ""
        conclusion = str(conclusion).strip()

        confidence = str(result.get("confidence") or "").strip()
        result["confidence"] = confidence if confidence in ("高", "中", "低") else (confidence or "未标注")

        risk = str(result.get("risk_level") or "").strip()
        result["risk_level"] = risk or "未标注"

        # 信息查询类问题：确定性地纠正「把名称/基本配置介绍写成运行异常」的跑偏结论。
        result["question_type"] = question_type
        if question_type == QUESTION_INFO:
            conclusion = INFO_CONCLUSION
            result["risk_level"] = INFO_RISK
        result["conclusion"] = conclusion

        result["evidence"] = self._as_list(result.get("evidence"))
        result["evidence_gaps"] = self._as_list(result.get("evidence_gaps"))
        result["suggestions"] = self._as_list(result.get("suggestions"))
        result["auto_fix_commands"] = self._as_list(result.get("auto_fix_commands"))
        result["verify_commands"] = self._as_list(result.get("verify_commands"))
        return result
