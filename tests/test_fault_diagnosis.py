"""故障诊断证据链测试（修复「VLAN 已配置却被判为未配置」）

复现用户反馈的问题：
  S1 实际已 `vlan batch 2 3`、G0/0/1 为 trunk 且允许 vlan 2/3 通过，
  但诊断输出「S1 的 VLAN 配置未成功……仅存在默认 Vlanif1 接口」。

根因：旧版只采集 `display ip routing-table` + `display ip interface brief` 两条三层命令，
VLAN（二层）根本不在采集范围内，模型把「没看到」当成「没配置」。

本测试守护三条契约：
  1. 采集命令必须覆盖二层证据（display vlan / display port vlan / current-configuration）；
  2. 程序必须能把回显解析成确定性事实，并把空回显标为「未采集到」而非「未配置」；
  3. 提示词必须包含「未采集 ≠ 未配置」「尊重用户前提」等约束，且事实被真正传给模型。

运行：python tests/test_fault_diagnosis.py
      pytest tests/test_fault_diagnosis.py
"""
import json
import os
import sys

project_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, project_root)
os.chdir(project_root)

from src.ai.fault_diagnosis import (
    FaultDiagnosis,
    INFO_CONCLUSION,
    INFO_RISK,
    QUESTION_CONFIG_CHECK,
    QUESTION_FAULT,
    QUESTION_INFO,
    build_collect_commands,
    build_question_guidance,
    classify_question,
    build_collect_manifest,
    parse_config_blocks,
    parse_config_protocol_wlan_facts,
    parse_config_sections,
    parse_config_vlan_batch,
    parse_bgp_peers,
    parse_ospf_peers,
    parse_version_facts,
    parse_wlan_runtime,
    parse_interface_brief,
    parse_ip_interface_brief,
    parse_port_vlan,
    parse_vlan_table,
    summarize_device,
    summarize_evidence,
)
from src.utils.prompt_loader import load_prompt

results = []


def check(name, ok, detail=""):
    results.append((name, ok, detail))
    print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f" -> {detail}" if detail else ""))


# --------------------------------------------------------------------------
# 真实风格的 eNSP/VRP 回显样本
# --------------------------------------------------------------------------
S1_DISPLAY_VLAN = """The total number of vlans is : 3
--------------------------------------------------------------------------------
U: Up;         D: Down;         TG: Tagged;         UT: Untagged;
MP: Vlan-mapping;               ST: Static;
--------------------------------------------------------------------------------
VID  Type    Ports
--------------------------------------------------------------------------------
1    common  UT:GE0/0/1(U)     GE0/0/2(D)     GE0/0/3(D)
2    common  UT:GE0/0/2(U)
3    common
"""

S1_PORT_VLAN = """Port                    Link Type    PVID  Trunk VLAN List
-------------------------------------------------------------------------------
GigabitEthernet0/0/1    trunk        1     2-3
GigabitEthernet0/0/2    access       2     -
GigabitEthernet0/0/3    access       3     -
"""

S1_INTF_BRIEF = """Interface                   PHY     Protocol  InUti OutUti   inErrors  outErrors
GigabitEthernet0/0/1        up      up           0%     0%          0          0
GigabitEthernet0/0/2        up      up           0%     0%          0          0
GigabitEthernet0/0/3        up      up           0%     0%          0          0
MEth0/0/1                   down    down         0%     0%          0          0
NULL0                       up      up(s)        0%     0%          0          0
"""

S1_IP_BRIEF = """Interface                         IP Address/Mask      Physical   Protocol
GigabitEthernet0/0/1              unassigned           up         up
Vlanif1                           unassigned           down       down
"""

S1_CONFIG = """#
sysname S1
#
vlan batch 2 3
#
interface Vlanif1
#
interface GigabitEthernet0/0/1
 port link-type trunk
 port trunk allow-pass vlan 2 to 3
#
interface GigabitEthernet0/0/2
 port link-type access
 port default vlan 2
#
interface GigabitEthernet0/0/3
 port link-type access
 port default vlan 3
#
return
"""

S1_OUTPUTS_OK = {
    "display vlan": S1_DISPLAY_VLAN,
    "display port vlan": S1_PORT_VLAN,
    "display interface brief": S1_INTF_BRIEF,
    "display ip interface brief": S1_IP_BRIEF,
    "display ip routing-table": "Route Flags: R - relay, D - download to fib\n"
                                "Destination/Mask    Proto   Pre  Cost  NextHop  Interface\n"
                                "0.0.0.0/0           Static  60   0     192.168.2.254  Vlanif1\n",
    "display current-configuration": S1_CONFIG,
}

# 旧版采集范围：只有两条三层命令（复现 bug 的输入）
S1_OUTPUTS_LEGACY = {
    "display ip interface brief": S1_IP_BRIEF,
    "display ip routing-table": "Destination/Mask    Proto   Pre  Cost  NextHop\n0.0.0.0/0  Static  60  0  192.168.2.254\n",
}

USER_QUESTION = "不考虑S1的vlanif接口的配置情况下请分析S1的vlan配置是否成功"


class CapturingLLM:
    """记录提示词并返回预设 JSON 的假 LLM"""

    def __init__(self, payload):
        self.payload = payload
        self.prompts = []

    def is_available(self):
        return True

    def invoke(self, prompt, **kwargs):
        self.prompts.append(prompt)
        return self.payload


# --------------------------------------------------------------------------
# 1. 采集命令选取
# --------------------------------------------------------------------------
def test_collect_commands_cover_layer2():
    cmds = build_collect_commands(USER_QUESTION)
    check("VLAN 问题采集 display vlan", "display vlan" in cmds, str(cmds))
    check("VLAN 问题采集 display port vlan", "display port vlan" in cmds, str(cmds))
    check("VLAN 问题采集 display interface brief", "display interface brief" in cmds, str(cmds))
    check("含「配置」关键词时采集 current-configuration",
          "display current-configuration" in cmds, str(cmds))
    check("无关协议命令不被拉起", "display ospf peer brief" not in cmds, str(cmds))


def test_collect_commands_light_for_ping():
    cmds = build_collect_commands("R1 无法 ping 通 R2，但是 R1 接口状态是 UP")
    check("ping 问题仍采集基础二维视图", "display vlan" in cmds and "display port vlan" in cmds, str(cmds))
    check("ping 问题不拉全量配置（控制耗时）",
          "display current-configuration" not in cmds, str(cmds))


def test_collect_commands_protocol_keywords():
    cmds = build_collect_commands("R1 和 R2 的 OSPF 邻居起不来")
    check("OSPF 关键词拉起邻居命令", "display ospf peer brief" in cmds, str(cmds))
    cmds2 = build_collect_commands("S1 疑似二层环路，STP 状态异常")
    check("STP 关键词拉起生成树命令", "display stp brief" in cmds2, str(cmds2))


def test_collect_commands_routing_protocol_views():
    bgp = build_collect_commands("R1的BGP邻居一直Active，无法Established")
    check("BGP 采集 peer 视角", "display bgp peer" in bgp and "display bgp ipv4 peer" in bgp, str(bgp))
    check("BGP 采集路由表视角", "display bgp routing-table" in bgp, str(bgp))
    check("BGP 不被误拉成 OSPF", not any("ospf" in c for c in bgp), str(bgp))
    check("BGP 配置问题采集当前配置", "display current-configuration" in bgp, str(bgp))

    rip = build_collect_commands("R2的RIP学不到路由")
    check("RIP 采集进程/接口视角", "display rip" in rip, str(rip))
    isis = build_collect_commands("IS-IS邻居状态异常")
    check("IS-IS 采集邻居与路由", "display isis peer" in isis and "display isis route" in isis, str(isis))
    ospfv3 = build_collect_commands("OSPFv3 IPv6邻居未建立")
    check("OSPFv3 使用 IPv6 协议视角", "display ospfv3 peer brief" in ospfv3, str(ospfv3))
    check("OSPFv3 不混入 IPv4 OSPF 视角", "display ospf peer brief" not in ospfv3, str(ospfv3))
    check("IPv6 路由与接口视角被补齐",
          "display ipv6 routing-table" in ospfv3 and "display ipv6 interface brief" in ospfv3,
          str(ospfv3))

    generic = build_collect_commands("R1邻居状态异常")
    check("未说明协议的邻居保留多视角",
          all(c in generic for c in ("display ospf peer brief", "display bgp peer",
                                     "display isis peer", "display lldp neighbor brief")),
          str(generic))


def test_collect_commands_wlan_views():
    cmds = build_collect_commands("AC1上SSID已配置但AP离线，终端无法上线")
    required = ("display wlan ac", "display ap all", "display ap-group all",
                "display ssid all", "display vap-profile all", "display security-profile all",
                "display station all", "display capwap client brief", "display radio all")
    check("WLAN 采集模板/AP/隧道/终端分层证据", all(c in cmds for c in required), str(cmds))
    check("WLAN 配置问题采集当前配置", "display current-configuration" in cmds, str(cmds))


# --------------------------------------------------------------------------
# 2. 解析器
# --------------------------------------------------------------------------
def test_parse_vlan_table():
    total, vlans = parse_vlan_table(S1_DISPLAY_VLAN)
    check("VLAN 总数解析", total == 3, str(total))
    check("VLAN 1/2/3 均被识别", set(vlans) == {1, 2, 3}, str(sorted(vlans)))
    check("VLAN 3 无端口", vlans.get(3) == "", repr(vlans.get(3)))
    check("VLAN 2 有端口", "GE0/0/2" in vlans.get(2, ""), repr(vlans.get(2)))


def test_parse_port_vlan():
    pv = parse_port_vlan(S1_PORT_VLAN)
    check("端口表解析出 3 个端口", len(pv) == 3, str(list(pv)))
    trunk = pv.get("GigabitEthernet0/0/1", {})
    check("G0/0/1 链路类型 trunk", trunk.get("link_type") == "trunk", str(trunk))
    check("G0/0/1 允许 VLAN 2-3", trunk.get("allow") == "2-3", str(trunk))
    check("G0/0/2 PVID 为 2", pv.get("GigabitEthernet0/0/2", {}).get("pvid") == "2",
          str(pv.get("GigabitEthernet0/0/2")))


def test_parse_interface_and_ip_brief():
    ifs = parse_interface_brief(S1_INTF_BRIEF)
    check("接口状态解析 5 条", len(ifs) == 5, str(len(ifs)))
    check("G0/0/1 为 up/up", ifs.get("GigabitEthernet0/0/1") == ("up", "up"),
          str(ifs.get("GigabitEthernet0/0/1")))
    check("MEth0/0/1 为 down/down", ifs.get("MEth0/0/1") == ("down", "down"),
          str(ifs.get("MEth0/0/1")))
    ips = parse_ip_interface_brief(S1_IP_BRIEF)
    check("三层接口解析跳过表头", "Interface" not in ips, str(list(ips)))
    check("Vlanif1 被识别为 down/down", ips.get("Vlanif1", ("", "", ""))[1:] == ("down", "down"),
          str(ips.get("Vlanif1")))


def test_parse_config_blocks():
    blocks = parse_config_blocks(S1_CONFIG)
    trunk = blocks.get("GigabitEthernet0/0/1", {})
    check("配置块识别 link-type trunk", trunk.get("link_type") == "trunk", str(trunk))
    check("配置块识别 allow-pass", trunk.get("trunk_allow") == "2 to 3", str(trunk))
    acc = blocks.get("GigabitEthernet0/0/2", {})
    check("配置块识别 default vlan", acc.get("default_vlan") == "2", str(acc))
    check("vlan batch 解析", parse_config_vlan_batch(S1_CONFIG) == "2 3",
          parse_config_vlan_batch(S1_CONFIG))


def test_parse_routing_protocol_runtime():
    ospf = """Area ID       Interface      Router ID      State    Pri
0.0.0.0       GE0/0/0        2.2.2.2        Full     1
0.0.0.0       GE0/0/1        3.3.3.3        Init     1
Total number of peers : 2
"""
    parsed = parse_ospf_peers(ospf)
    check("OSPF 解析出两条邻居", len(parsed["peers"]) == 2, str(parsed))
    check("OSPF 状态计数正确", parsed["states"].get("full") == 1 and parsed["states"].get("init") == 1,
          str(parsed["states"]))
    check("OSPF 总数证据被保留", parsed["totals"] == [2], str(parsed["totals"]))

    bgp = """Total number of peers : 2
10.0.0.2        65002         0    0    0    00:01:02    Established   1
10.0.0.3        65003         0    0    0    00:00:00    Active         0
"""
    parsed_bgp = parse_bgp_peers(bgp)
    check("BGP 解析出对端 AS 与状态", len(parsed_bgp["peers"]) == 2, str(parsed_bgp))
    check("BGP Established/Active 被区分",
          parsed_bgp["states"].get("established") == 1 and parsed_bgp["states"].get("active") == 1,
          str(parsed_bgp["states"]))

    empty = parse_bgp_peers("Total number of peers : 0\n")
    check("BGP 明确 Total 0 才作为数量证据", empty["totals"] == [0] and not empty["peers"], str(empty))

    route_facts, _ = summarize_device("R1", {
        "display bgp routing-table": "Total Number of Routes: 1\n*> 10.1.0.0/24 10.0.0.2 0 65002 65001 i\n",
    }, expected=["display bgp routing-table"])
    check("BGP 路由的 *> 标记不被漏计", any("共 1 条路由" in f for f in route_facts), str(route_facts))


def test_parse_config_protocol_and_wlan():
    config = """#
ospf 1
 router id 1.1.1.1
 area 0.0.0.0
  network 10.0.0.0 0.0.0.255
#
bgp 65001
 router id 1.1.1.1
 peer 2.2.2.2 as-number 65002
#
ip route-static 192.168.2.0 255.255.255.0 10.0.0.2
#
wlan
 ssid-profile name student
  ssid student
 vap-profile name vap1
  ssid-profile student
  service-vlan vlan-id 10
  security-profile sec1
  forward-mode tunnel
  vap-enable
 security-profile name sec1
  security open
 ap-group name g1
  vap-profile vap1 wlan 1 radio all
#
return
"""
    sections = parse_config_sections(config)
    check("OSPF 配置视图被切分", "ospf 1" in sections, str(list(sections)))
    check("VAP 配置视图被切分", "vap-profile name vap1" in sections, str(list(sections)))
    facts = parse_config_protocol_wlan_facts(config)
    text = "；".join(facts)
    check("协议事实含 OSPF 网段宣告", "network 10.0.0.0 0.0.0.255" in text, text)
    check("协议事实含 BGP 对端", "peer 2.2.2.2 as-number 65002" in text, text)
    check("静态路由证据被保留", "ip route-static 192.168.2.0" in text, text)
    check("SSID/VAP 引用证据被保留", "ssid-profile student" in text and "service-vlan vlan-id 10" in text, text)
    check("AP 组引用 VAP 证据被保留", "vap-profile vap1 wlan 1 radio all" in text, text)


def test_wlan_runtime_evidence_layers():
    ap_out = """Total: 2
AP1  online
AP2  offline
"""
    station_out = """Total: 3
STA1  online
STA2  online
STA3  inactive
"""
    parsed_ap = parse_wlan_runtime(ap_out)
    parsed_sta = parse_wlan_runtime(station_out)
    check("AP online/offline 被区分",
          parsed_ap["states"].get("online") == 1 and parsed_ap["states"].get("offline") == 1,
          str(parsed_ap))
    check("AP 总数明确为 2", parsed_ap["totals"] == [2], str(parsed_ap))
    check("终端 online/inactive 被区分",
          parsed_sta["states"].get("online") == 2 and parsed_sta["states"].get("inactive") == 1,
          str(parsed_sta))
    check("空/未识别回显不猜测数量为零", parse_wlan_runtime("暂无数据") == {}, str(parse_wlan_runtime("暂无数据")))

    outputs = {
        "display ap all": ap_out,
        "display station all": station_out,
        "display ssid all": "Total: 1\n0 student\n",
        "display current-configuration": S1_CONFIG,
    }
    facts, _ = summarize_device("AC1", outputs)
    text = "\n".join(facts)
    check("诊断事实包含 AP 在线状态", "display ap all" in text and "online=1" in text and "offline=1" in text, text)
    check("诊断事实包含终端状态", "display station all" in text and "online=2" in text, text)


def test_protocol_unsupported_is_gap_not_failure():
    outputs = {
        "display ospf peer brief": "Error: Unrecognized command found at '^' position.",
        "display bgp peer": None,
        "display current-configuration": "#\nsysname R1\n#\nreturn\n",
    }
    facts, gaps = summarize_device("R1", outputs,
                                   expected=["display ospf peer brief", "display bgp peer",
                                             "display current-configuration"])
    text = "\n".join(gaps)
    check("协议命令不支持记为缺口", "该设备不支持" in text, text)
    check("未采集的 BGP 命令记为缺口", "display bgp peer" in text and "不能据此判断" in text, text)
    check("协议缺口不冒充配置事实", not any("BGP 配置失败" in f for f in facts), "\n".join(facts))


# --------------------------------------------------------------------------
# 3. 事实生成（核心：不能把「没采集」写成「没配置」）
# --------------------------------------------------------------------------
def test_facts_report_vlan_created():
    facts, gaps = summarize_device("S1", S1_OUTPUTS_OK)
    text = "\n".join(facts)
    check("事实中报出 VLAN 2 已创建", "VLAN 2（端口" in text, text[:120])
    check("事实中报出 VLAN 3 无端口", "VLAN 3（已创建，无端口加入）" in text, text[:200])
    check("事实中包含 trunk 与允许 VLAN",
          "trunk" in text and "允许 VLAN 2-3" in text, text[:200])
    check("事实中引用 current-configuration 的 vlan batch",
          "vlan batch 2 3" in text, text[:200])
    check("完整采集时无证据缺口", not gaps, str(gaps))


def test_management_port_marked_irrelevant():
    facts, _ = summarize_device("S1", S1_OUTPUTS_OK)
    text = "\n".join(facts)
    check("管理口被标注为与业务无关", "与业务转发无关" in text, text[:200])
    check("管理口单独成行、不与业务接口混列",
          "MEth0/0/1" not in text.split("与业务转发无关")[0].split("业务接口状态")[-1],
          text[:200])


def test_legacy_collection_records_gap_not_conclusion():
    """旧版只采两条三层命令时：必须显式记为「未采集到」，而不是暗示「未配置」"""
    facts, gaps = summarize_device("S1", S1_OUTPUTS_LEGACY)
    gap_text = "\n".join(gaps)
    check("缺 display vlan 记为证据缺口", "display vlan" in gap_text, gap_text)
    check("缺口说明禁止当作未配置", "不能据此判断" in gap_text, gap_text)
    check("事实中不出现「未创建/未配置」的否定断言",
          not any(w in "\n".join(facts) for w in ("未创建", "未配置")), "\n".join(facts))


def test_unsupported_command_not_counted_as_absent():
    """路由器不支持 display vlan 时，只能算「没有这个视角」，不能算「没有 VLAN」"""
    router_out = {
        "display vlan": "Error: Unrecognized command found at '^' position.",
        "display port vlan": "Error: Unrecognized command found at '^' position.",
        "display interface brief": "Interface                   PHY     Protocol\n"
                                   "GigabitEthernet0/0/0        up      up\n",
        "display ip interface brief": "Interface    IP Address/Mask   Physical  Protocol\n"
                                      "GigabitEthernet0/0/0   10.0.0.1/24   up   up\n",
        "display ip routing-table": "Destination/Mask  Proto  Pre  Cost  NextHop\n",
    }
    facts, gaps = summarize_device("R1", router_out)
    gap_text = "\n".join(gaps)
    check("命令不支持被识别为缺口", "该设备不支持" in gap_text, gap_text)
    check("命令不支持时给出「不能据此判断」警告", "不能据此判断" in gap_text, gap_text)
    check("不支持的命令不被当作事实解析",
          not any("未解析到 VLAN 行" in f for f in facts), "\n".join(facts))


def test_summarize_evidence_multi_device():
    text = summarize_evidence({"S1": S1_OUTPUTS_OK, "R1": {"display vlan": None}})
    check("多设备分段输出", "设备 S1：" in text and "设备 R1：" in text, text[:80])
    check("空回显设备给出缺口", "未采集到" in text, text[-200:])


def test_manifest_declares_blind_spot():
    manifest = build_collect_manifest(
        list(S1_OUTPUTS_OK.keys()),
        {"S1": {"display vlan": None, "display port vlan": S1_PORT_VLAN}},
    )
    check("说明 ip interface brief 只含三层接口",
          "只显示已配置 IP 的三层接口" in manifest, manifest[:200])
    check("提示 VLAN 证据应看 display vlan",
          "VLAN 是否存在看" in manifest, manifest[-260:])
    check("空回显命令在清单中标注",
          "display vlan" in manifest and "不得当作「未配置」" in manifest, manifest[-200:])
    check("说明 ip interface brief 未列出不能推断 down",
          "没出现在该清单里" in manifest and "推断它 down/不存在" in manifest, manifest[-520:])


# --------------------------------------------------------------------------
# 3.5 问题类型判定（信息查询不能被硬套成「配置已写入但运行异常」）
# --------------------------------------------------------------------------
def test_question_type_classification():
    check("AC 名字与基本配置是信息查询",
          classify_question("ac的名字以及基本配置分析一下") == QUESTION_INFO,
          classify_question("ac的名字以及基本配置分析一下"))
    check("「是否成功」是配置判定",
          classify_question(USER_QUESTION) == QUESTION_CONFIG_CHECK,
          classify_question(USER_QUESTION))
    check("ping 不通是故障排查",
          classify_question("R1 无法 ping 通 R2，但是 R1 接口状态是 UP") == QUESTION_FAULT,
          classify_question("R1 无法 ping 通 R2，但是 R1 接口状态是 UP"))
    check("BGP Active 是故障排查",
          classify_question("R1的BGP邻居一直Active，无法建立") == QUESTION_FAULT,
          classify_question("R1的BGP邻居一直Active，无法建立"))
    check("「能不能帮我看看」不被误判为故障",
          classify_question("能不能帮我看看S1的基本配置") == QUESTION_INFO,
          classify_question("能不能帮我看看S1的基本配置"))

    info_guide = build_question_guidance(QUESTION_INFO)
    check("信息查询指引固定信息查询结论", INFO_CONCLUSION in info_guide and INFO_RISK in info_guide,
          info_guide)
    check("信息查询指引禁止运行异常结论", "运行异常" in info_guide and "不要" in info_guide, info_guide)


def test_ac_query_collects_wlan_views():
    cmds = build_collect_commands("ac的名字以及基本配置分析一下")
    check("裸 AC 触发 WLAN 分层采集",
          all(c in cmds for c in ("display wlan ac", "display ap all", "display ssid all",
                                  "display vap-profile all", "display station all")), str(cmds))
    check("名字/基本配置采集当前配置与版本",
          "display current-configuration" in cmds and "display version" in cmds, str(cmds))
    harmless = build_collect_commands("查看S1的MAC地址表和ACL策略")
    check("mac/acl/access 不被误判为 AC",
          not any(c in harmless for c in ("display ap all", "display ssid all")), str(harmless))


def test_ac_info_query_guard():
    """即使模型跑偏输出「配置已写入但运行异常」，程序也应按问题类型纠正。"""
    llm = CapturingLLM(json.dumps({
        "analysis": "AC1 的名称为 AC1，空闲口 down。",
        "conclusion": "配置已写入但运行异常",
        "confidence": "中",
        "risk_level": "中",
        "evidence": ["display current-configuration：sysname AC1"],
        "evidence_gaps": [],
        "suggestions": [],
        "auto_fix_commands": [],
        "verify_commands": [],
    }, ensure_ascii=False))
    res = FaultDiagnosis(llm).diagnose("ac的名字以及基本配置分析一下",
                                       {"AC1": {"display current-configuration": S1_CONFIG}},
                                       collect_commands=["display current-configuration"])
    prompt = llm.prompts[0]
    check("提示词注入信息查询指引", "问题类型：信息查询 / 配置说明" in prompt, prompt[:400])
    check("信息查询结论被程序纠正", res.get("conclusion") == INFO_CONCLUSION, str(res.get("conclusion")))
    check("信息查询风险等级为未评估", res.get("risk_level") == INFO_RISK, str(res.get("risk_level")))
    check("结果标记 question_type", res.get("question_type") == QUESTION_INFO, str(res.get("question_type")))


def test_sysname_and_version_facts():
    cfg = "#\nsysname AC1\n#\ninterface Vlanif10\n ip address 192.168.10.254 255.255.255.0\n#\nreturn\n"
    ver = ("Huawei Versatile Routing Platform Software\n"
           "VRP (R) software, Version 5.170 (AC6005 V200R005C10SPC607)\n"
           "Huawei AC6005 uptime is 0 day(s), 0 hour(s), 15 minute(s), 4 second(s).\n")
    facts, _ = summarize_device("AC1", {
        "display current-configuration": cfg,
        "display version": ver,
    }, expected=["display current-configuration", "display version"])
    text = "\n".join(facts)
    check("事实含 sysname 设备名称", "设备名称（sysname）：AC1" in text, text[:400])
    check("事实含 VRP 版本与设备型号",
          "5.170" in text and "AC6005" in text, text[:400])
    check("版本解析器单独可用",
          any("VRP 软件版本" in f for f in parse_version_facts(ver)), str(parse_version_facts(ver)))


# --------------------------------------------------------------------------
# 4. 提示词契约
# --------------------------------------------------------------------------
def test_prompt_contracts():
    tpl = load_prompt("fault_diagnosis.txt")
    for key in ("{fault_description}", "{collect_manifest}", "{evidence_facts}", "{device_outputs}"):
        check(f"提示词含占位符 {key}", key in tpl)
    check("提示词禁止「没看到=没有」", "没看到" in tpl and "没有" in tpl)
    check("提示词要求输出证据缺口", "evidence_gaps" in tpl)
    check("提示词要求尊重用户前提", "不考虑" in tpl)
    check("提示词区分精确否定与缺口", "明确否定" in tpl)
    check("提示词要求是非题先给结论", "结论" in tpl)
    check("提示词包含路由协议分层规则", "BGP" in tpl and "OSPFv3" in tpl and "路由表只说明" in tpl)
    check("提示词包含 WLAN 分层规则", "SSID/VAP 模板存在不代表 AP 已上线" in tpl)
    check("提示词含问题类型指引占位符", "{question_guidance}" in tpl)
    check("提示词禁止把信息查询写成故障结论", "信息查询" in tpl and "不要输出任何故障结论" in tpl)
    check("提示词声明 ip interface brief 未列出不能推断 down",
          "没有出现在 `display ip interface brief` 里" in tpl and "不能推断它 down" in tpl)
    # 花括号必须转义，否则 .format 会抛 KeyError
    try:
        tpl.format(fault_description="x", collect_manifest="y", evidence_facts="z",
                   device_outputs="{}", question_guidance="g")
        ok = True
    except Exception as e:  # noqa: BLE001
        ok = False
        print(f"    format 失败: {e}")
    check("提示词可被 format 渲染", ok)


# --------------------------------------------------------------------------
# 5. 端到端（假 LLM）
# --------------------------------------------------------------------------
def test_diagnose_passes_facts_to_llm():
    payload = json.dumps({
        "analysis": "S1 的 VLAN 配置成功：display vlan 显示 VLAN 2、3 已创建。",
        "conclusion": "配置成功",
        "confidence": "高",
        "risk_level": "低",
        "evidence": ["display vlan 显示 VLAN 2、3", "current-configuration 含 vlan batch 2 3"],
        "evidence_gaps": [],
        "suggestions": ["如需二层互通，把端口加入对应 VLAN"],
        "auto_fix_commands": [],
        "verify_commands": ["display vlan", "display port vlan"],
    }, ensure_ascii=False)
    llm = CapturingLLM(payload)
    diag = FaultDiagnosis(llm)
    res = diag.diagnose(USER_QUESTION, {"S1": S1_OUTPUTS_OK},
                        collect_commands=list(S1_OUTPUTS_OK.keys()))

    prompt = llm.prompts[0]
    check("提示词包含用户原始问题", USER_QUESTION in prompt)
    check("提示词包含确定性事实块", "关键事实（由程序从回显中确定性解析" in prompt)
    check("提示词事实含 VLAN 2", "VLAN 2" in prompt)
    check("提示词事实含 trunk 允许列表", "允许 VLAN 2-3" in prompt)
    check("提示词包含采集边界说明", "采集边界" in prompt)
    check("提示词含 display vlan 原始回显", "The total number of vlans is : 3" in prompt)
    check("结果保留 conclusion", res.get("conclusion") == "配置成功", str(res.get("conclusion")))
    check("结果置信度归一化", res.get("confidence") == "高", str(res.get("confidence")))
    check("结果证据列表被保留", len(res.get("evidence") or []) == 2, str(res.get("evidence")))
    check("结果字段齐全",
          all(k in res for k in ("analysis", "suggestions", "auto_fix_commands",
                                 "verify_commands", "risk_level")), str(list(res)))


def test_diagnose_legacy_output_shape():
    """兼容旧调用：{'R1': {'routing': ..., 'interfaces': ...}}"""
    payload = '{"analysis": "缺少证据", "confidence": "低"}'
    llm = CapturingLLM(payload)
    res = FaultDiagnosis(llm).diagnose("R1 无法 ping 通 R2",
                                       {"R1": {"routing": "", "interfaces": ""}})
    check("旧结构不抛异常", isinstance(res, dict) and res.get("analysis") == "缺少证据", str(res))
    check("旧结构缺失证据记入缺口", "未采集到" in llm.prompts[0], "提示词无缺口标记")
    check("缺省字段补全为空列表", res.get("suggestions") == [] and res.get("evidence_gaps") == [], str(res))


def test_diagnose_plain_text_fallback():
    llm = CapturingLLM("这不是 JSON，只是纯文本分析")
    res = FaultDiagnosis(llm).diagnose("S1 VLAN 是否配置成功", {"S1": S1_OUTPUTS_OK})
    check("非 JSON 回复降级为 analysis", "纯文本分析" in res.get("analysis", ""), str(res))
    check("降级结果字段仍齐全", res.get("confidence") == "低" and res.get("suggestions") == [], str(res))


def main():
    print("=" * 60)
    for fn in (
        test_collect_commands_cover_layer2,
        test_collect_commands_light_for_ping,
        test_collect_commands_protocol_keywords,
        test_collect_commands_routing_protocol_views,
        test_collect_commands_wlan_views,
        test_parse_vlan_table,
        test_parse_port_vlan,
        test_parse_interface_and_ip_brief,
        test_parse_config_blocks,
        test_parse_routing_protocol_runtime,
        test_parse_config_protocol_and_wlan,
        test_wlan_runtime_evidence_layers,
        test_protocol_unsupported_is_gap_not_failure,
        test_facts_report_vlan_created,
        test_management_port_marked_irrelevant,
        test_legacy_collection_records_gap_not_conclusion,
        test_unsupported_command_not_counted_as_absent,
        test_summarize_evidence_multi_device,
        test_manifest_declares_blind_spot,
        test_question_type_classification,
        test_ac_query_collects_wlan_views,
        test_ac_info_query_guard,
        test_sysname_and_version_facts,
        test_prompt_contracts,
        test_diagnose_passes_facts_to_llm,
        test_diagnose_legacy_output_shape,
        test_diagnose_plain_text_fallback,
    ):
        print(f"\n--- {fn.__name__} ---")
        fn()

    print("\n" + "=" * 60)
    passed = sum(1 for _, ok, _ in results if ok)
    print(f"故障诊断测试结果: {passed}/{len(results)} 通过")
    for n, ok, d in results:
        if not ok:
            print(f"  未通过: {n} -> {d}")
    print("=" * 60)
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())
