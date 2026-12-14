"""路由协议与 WLAN 配置/查询测试

覆盖两类此前的缺口：
1. BGP/RIP/IS-IS 查询被通用“路由”规则误查成 IPv4 路由表；
2. WLAN 的 SSID/VAP/安全模板/AP 组没有意图规范与确定性模板，
   AC 上执行 AP 绑定还可能把下发目标误设为 AP 本身。

运行：python tests/test_protocol_wlan_commands.py
      pytest tests/test_protocol_wlan_commands.py
"""
import os
import sys

project_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, project_root)
os.chdir(project_root)

from src.ai.command_gen import CommandGenerator
from src.ai.rule_parser import RuleParser
from src.utils.prompt_loader import load_prompt

results = []


def check(name, ok, detail=""):
    results.append((name, ok, detail))
    print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f" -> {detail}" if detail else ""))


def generate(action, parameters):
    cg = CommandGenerator(llm_client=None)
    return cg.generate({"device": "R1", "action": action, "parameters": parameters})


def test_bgp_commands():
    cmds = generate("config_bgp", {
        "as_number": 65001, "router_id": "1.1.1.1", "peer": "2.2.2.2",
        "peer_as": 65002, "network": "10.0.0.0/24", "import_routes": ["static"],
    })
    check("BGP 进入本地 AS 视图", "bgp 65001" in cmds, str(cmds))
    check("BGP Router ID 正确", "router id 1.1.1.1" in cmds, str(cmds))
    check("BGP 对端 AS 正确", "peer 2.2.2.2 as-number 65002" in cmds, str(cmds))
    check("BGP 网段使用掩码而非通配符", "network 10.0.0.0 255.255.255.0" in cmds, str(cmds))
    check("BGP 视图正确闭合", cmds[-1] == "quit", str(cmds))
    check("缺少本地 AS 时不臆造", generate("config_bgp", {"peer": "2.2.2.2"}) == [], "")


def test_rip_commands():
    cmds = generate("config_rip", {"process": 1, "version": 2,
                                   "networks": ["10.0.0.0/24", "192.168.1.0/24"],
                                   "undo_summary": True})
    check("RIP 进入进程视图", "rip 1" in cmds, str(cmds))
    check("RIP 使用 version 2", "version 2" in cmds, str(cmds))
    check("RIP network 使用自然网段", "network 10.0.0.0" in cmds and "network 192.168.1.0" in cmds, str(cmds))
    check("RIP network 后不带掩码", not any(c.endswith("/24") for c in cmds), str(cmds))
    check("RIP 关闭自动汇总", "undo summary" in cmds, str(cmds))


def test_isis_commands():
    cmds = generate("config_isis", {"process": 1,
                                    "network_entity": "10.0000.0000.0001.00",
                                    "is_level": "level-1-2"})
    check("IS-IS 进入进程视图", "isis 1" in cmds, str(cmds))
    check("IS-IS NET 正确", "network-entity 10.0000.0000.0001.00" in cmds, str(cmds))
    check("IS-IS 级别正确", "is-level level-1-2" in cmds, str(cmds))
    check("缺少 NET 时不臆造", generate("config_isis", {"process": 1}) == [], "")


def test_wlan_ssid_commands():
    cmds = generate("config_wlan_ssid", {"name": "student"})
    check("SSID 使用 ssid-profile 视图", "ssid-profile name student" in cmds, str(cmds))
    check("SSID 名称独立配置", "ssid student" in cmds, str(cmds))
    check("SSID 两层视图正确闭合", cmds[-2:] == ["quit", "quit"], str(cmds))
    check("含空格的 SSID 加引号", 'ssid "student wifi"' in generate("config_wlan_ssid", {"name": "student wifi"}), "")


def test_vap_profile_commands():
    cmds = generate("config_vap_profile", {
        "name": "vap1", "ssid_profile": "student", "service_vlan": 10,
        "security_profile": "sec1", "forward_mode": "tunnel",
    })
    check("VAP 进入模板视图", "vap-profile name vap1" in cmds, str(cmds))
    check("VAP 引用 SSID 模板", "ssid-profile student" in cmds, str(cmds))
    check("VAP 业务 VLAN 使用 vlan-id 语法", "service-vlan vlan-id 10" in cmds, str(cmds))
    check("VAP 引用安全模板", "security-profile sec1" in cmds, str(cmds))
    check("VAP 转发模式正确", "forward-mode tunnel" in cmds, str(cmds))
    check("VAP 默认启用", "vap-enable" in cmds, str(cmds))
    check("VAP 两层视图正确闭合", cmds[-2:] == ["quit", "quit"], str(cmds))
    cg = CommandGenerator(llm_client=None)
    commented = cg.generate_with_comments({"action": "config_vap_profile", "parameters": {
        "name": "vap1", "ssid_profile": "student",
    }})
    quit_comments = [item["comment"] for item in commented if item["command"] == "quit"]
    check("WLAN 视图 quit 注释按层级推导", quit_comments == ["返回上一级视图", "返回系统视图"],
          str(quit_comments))


def test_security_profile_commands():
    open_cmds = generate("config_security_profile", {"name": "open1", "security_policy": "open"})
    check("开放认证模板", "security open" in open_cmds, str(open_cmds))
    psk_cmds = generate("config_security_profile", {
        "name": "sec1", "security_policy": "WPA2-PSK", "key": "12345678",
    })
    check("WPA2-PSK 命令正确", "security wpa2 psk pass-phrase 12345678 aes" in psk_cmds, str(psk_cmds))
    dot1x_cmds = generate("config_security_profile", {
        "name": "sec2", "security_policy": "WPA2-802.1X",
    })
    check("WPA2-802.1X 不要求 PSK 密钥", "security wpa2 dot1x aes" in dot1x_cmds, str(dot1x_cmds))
    check("缺密钥时不编造 PSK", not any(c.startswith("security wpa2 psk") for c in
                                        generate("config_security_profile", {"name": "sec3", "security_policy": "wpa2"})), "")


def test_ap_group_and_binding_commands():
    group_cmds = generate("config_ap_group", {
        "name": "g1", "vap_profile": "vap1", "wlan_id": 1, "radio": "all",
        "service_vlan": 10,
    })
    check("AP 组视图正确", "ap-group name g1" in group_cmds, str(group_cmds))
    check("AP 组引用 VAP 到射频", "vap-profile vap1 wlan 1 radio all service-vlan vlan-id 10" in group_cmds,
          str(group_cmds))
    bind_cmds = generate("config_ap_binding", {"ap_name": "AP1", "ap_group": "g1"})
    check("AP 绑定进入 AP 视图", "ap name AP1" in bind_cmds, str(bind_cmds))
    check("AP 绑定加入指定组", "ap-group g1" in bind_cmds, str(bind_cmds))


def test_rule_parser_protocol_show():
    rp = RuleParser()
    cases = [
        ("查看R1的BGP邻居状态", "display bgp ipv4 peer"),
        ("查看R1的BGP路由表", "display bgp routing-table"),
        ("查询R2的RIP状态", "display rip"),
        ("查看R3的IS-IS邻居", "display isis peer"),
        ("查看R1的OSPFv3邻居", "display ospfv3 peer brief"),
        ("查看R1的IPv6路由表", "display ipv6 routing-table"),
    ]
    for text, expected in cases:
        tasks = rp.parse(text)
        actual = tasks[0]["parameters"].get("command") if tasks else None
        check(f"协议查询：{text}", actual == expected, str(actual))


def test_rule_parser_wlan_show():
    rp = RuleParser()
    cases = [
        ("查看AC1的SSID配置", "display ssid all"),
        ("查看AC1的AP状态", "display ap all"),
        ("查看AC1的CAPWAP状态", "display capwap client brief"),
        ("查看AC1的终端关联", "display station all"),
        ("查看AC1的VAP模板", "display vap-profile all"),
    ]
    for text, expected in cases:
        tasks = rp.parse(text)
        actual = tasks[0]["parameters"].get("command") if tasks else None
        check(f"无线查询：{text}", actual == expected, str(actual))


def test_rule_parser_wlan_config():
    rp = RuleParser()
    text = "在AC1上创建SSID student，VAP模板vap1绑定SSID student、业务VLAN 10、安全模板sec1，隧道转发"
    tasks = rp.parse(text)
    actions = [t.get("action") for t in tasks]
    check("无线配置拆为 SSID 与 VAP 两个任务", actions == ["config_wlan_ssid", "config_vap_profile"], str(actions))
    check("无线配置下发目标是 AC1", all(t.get("device") == "AC1" for t in tasks), str(tasks))
    vap = next((t for t in tasks if t.get("action") == "config_vap_profile"), {})
    p = vap.get("parameters", {})
    check("VAP 规则解析引用与业务 VLAN", p.get("ssid_profile") == "student" and p.get("service_vlan") == 10, str(p))

    bind = rp.parse("在AC1上把AP1加入AP组g1")
    check("AP 绑定任务下发目标为 AC", bind and bind[0].get("device") == "AC1", str(bind))
    check("AP 绑定参数区分 AP 与 AP 组",
          bind and bind[0]["parameters"].get("ap_name") == "AP1" and
          bind[0]["parameters"].get("ap_group") == "g1", str(bind))

    combo = rp.parse("在AC1上创建AP组g1，将VAP模板vap1应用到radio 1，并把AP1加入g1")
    combo_actions = [t.get("action") for t in combo]
    check("AP 组应用 VAP 不误判为新建 VAP", combo_actions == ["config_ap_group", "config_ap_binding"],
          str(combo_actions))


def test_rule_parser_routing_config():
    rp = RuleParser()
    bgp = rp.parse("在R1上配置BGP 65001，Router ID 1.1.1.1，邻居2.2.2.2 AS 65002，宣告10.0.0.0/24")
    check("BGP 规则解析任务类型", bgp and bgp[0]["action"] == "config_bgp", str(bgp))
    check("BGP 规则解析 AS/对端/网段",
          bgp and bgp[0]["parameters"].get("as_number") == 65001 and
          bgp[0]["parameters"].get("peer") == "2.2.2.2" and
          bgp[0]["parameters"].get("networks") == ["10.0.0.0/24"], str(bgp))
    rip = rp.parse("在R2上配置RIP，宣告10.0.0.0/24")
    check("中文紧邻 RIP 也能解析", rip and rip[0]["action"] == "config_rip", str(rip))


def test_prompt_contracts():
    intent = load_prompt("intent_parser.txt")
    command = load_prompt("command_gen.txt")
    check("意图提示词含 WLAN 模板规范", all(k in intent for k in
          ("config_wlan_ssid", "config_vap_profile", "config_security_profile", "config_ap_binding")))
    check("命令提示词含 WLAN 正确视图顺序", "ssid-profile name" in command and "service-vlan vlan-id" in command)
    check("命令提示词含路由协议规则", all(k in command for k in ("bgp <AS>", "rip <进程>", "network-entity <NET>")))
    try:
        intent.format(topology_context="", user_input="")
        command.format(task="")
        ok = True
    except Exception as e:  # noqa: BLE001
        ok = False
        print(e)
    check("提示词 format 无未转义花括号", ok)


def main():
    print("=" * 60)
    for fn in (
        test_bgp_commands, test_rip_commands, test_isis_commands,
        test_wlan_ssid_commands, test_vap_profile_commands,
        test_security_profile_commands, test_ap_group_and_binding_commands,
        test_rule_parser_protocol_show, test_rule_parser_wlan_show,
        test_rule_parser_wlan_config, test_rule_parser_routing_config,
        test_prompt_contracts,
    ):
        print(f"\n--- {fn.__name__} ---")
        fn()
    print("\n" + "=" * 60)
    passed = sum(1 for _, ok, _ in results if ok)
    print(f"路由协议/WLAN 测试结果: {passed}/{len(results)} 通过")
    for n, ok, d in results:
        if not ok:
            print(f"  未通过: {n} -> {d}")
    print("=" * 60)
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())
