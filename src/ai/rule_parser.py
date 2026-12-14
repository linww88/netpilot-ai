"""本地规则解析器（不依赖大模型）

作用
----
把常见的中文网络配置指令，用正则确定性地解析为结构化任务，
再交给 `CommandGenerator` 的模板生成华为 VRP 命令。

为什么要它
--------
1. 未配置 `.env` 时，`IntentParser` 会抛 `LLMUnavailableError`，
   此时常见指令仍可用本地规则解析，保证基础功能可用；
2. 大模型返回空结果或参数缺失时，可作为兜底，避免"命令少了一半"；
3. 解析过程完全确定、可测试，不依赖网络。

覆盖范围（常见中考场景）
------------------------
- Trunk / Access / Hybrid 口配置（链路类型 + 放通 VLAN + PVID）
- 接口 IP 地址
- VLAN 三层接口（SVI / Vlanif）网关
- 创建 VLAN（单个 / 批量 / 区间）
- OSPF（进程、区域、network）
- 静态路由
- 查询命令（路由表 / 接口 / 版本 / 当前配置等）
"""
import re
from typing import Any, Dict, List, Optional, Tuple

from .command_gen import CommandGenerator


# 设备名：字母前缀 + 数字，如 R1 / S1 / AR2 / LSW1 / SW3
_DEVICE_RE = r"[A-Za-z]{1,5}\d{1,3}"

# 接口：允许缩写与完整名，物理口必须带 x/y/z 斜杠
_IFACE_FULL_RE = re.compile(
    r"((?:GigabitEthernet|XGigabitEthernet|Ethernet|Eth|GE|Gi|G|E|Serial|S|MEth|NULL)"
    r"\s*\d+(?:/\d+){1,3}(?:\.\d+)?)",
    re.IGNORECASE,
)
_IFACE_VLANIF_RE = re.compile(r"\b(vlanif\s*\d+)\b", re.IGNORECASE)

_SHOW_MAP = [
    # 协议专用查询必须排在通用“路由”之前，否则 BGP/RIP/IS-IS 会被误查成 IPv4 路由表
    ("ospfv3邻居", "display ospfv3 peer brief"),
    ("ospfv3接口", "display ospfv3 interface"),
    ("ospf邻居", "display ospf peer brief"),
    ("ospf接口", "display ospf interface"),
    ("ospf错误", "display ospf error"),
    ("ospf", "display ospf brief"),
    ("bgp邻居", "display bgp ipv4 peer"),
    ("bgp路由表", "display bgp routing-table"),
    ("bgp", "display bgp peer"),
    ("isis邻居", "display isis peer"),
    ("isis路由", "display isis route"),
    ("isis接口", "display isis interface"),
    ("isis", "display isis brief"),
    ("rip", "display rip"),
    ("vrrp", "display vrrp"),
    ("ipv6路由表", "display ipv6 routing-table"),
    ("ipv6接口", "display ipv6 interface brief"),
    ("capwap", "display capwap client brief"),
    ("无线ap状态", "display ap all"),
    ("ap上线", "display ap all"),
    ("ap状态", "display ap all"),
    ("capwap", "display capwap client brief"),
    ("终端状态", "display station all"),
    ("终端关联", "display station all"),
    ("vap模板", "display vap-profile all"),
    ("ssid", "display ssid all"),
    ("安全模板", "display security-profile all"),
    ("ap组", "display ap-group all"),
    ("无线状态", "display wlan ac"),
    ("射频状态", "display radio all"),
    ("路由表", "display ip routing-table"),
    ("路由", "display ip routing-table"),
    ("接口状态", "display ip interface brief"),
    ("接口", "display ip interface brief"),
    ("版本", "display version"),
    ("当前配置", "display current-configuration"),
    ("配置", "display current-configuration"),
    ("mac", "display mac-address"),
    ("arp", "display arp"),
    ("vlan", "display vlan"),
    ("邻居", "display lldp neighbor brief"),
]


class RuleParser:
    """基于正则的本地意图解析器"""

    def __init__(self):
        self._vlan = CommandGenerator(llm_client=None)

    # ------------------------------------------------------------------
    # 对外入口
    # ------------------------------------------------------------------
    def can_handle(self, text: str) -> bool:
        """能否解析（有可识别的意图关键字即可）"""
        return bool(self.parse(text))

    def parse(self, text: str) -> List[Dict[str, Any]]:
        """解析指令，返回任务列表（无法识别时返回空列表）"""
        if not text or not text.strip():
            return []
        raw = text.strip()
        t = raw.lower()

        devices = self._extract_devices(raw)
        iface = self._extract_interface(raw)

        # 1) 查询类：查看 / 显示 / 查询（且不含配置动词）
        if self._is_show(t):
            cmd = self._show_command(t)
            if cmd:
                return [self._task(devices[0] if devices else "", "show_command",
                                   {"command": cmd})]

        # 2) WLAN 模板/AP 组（AC 上的配置，不是二层交换机 VLAN）
        if self._is_wlan(t) and devices:
            wlan_tasks = self._parse_wlan(raw, t, devices)
            if wlan_tasks:
                return wlan_tasks

        # 3) BGP / RIP / IS-IS
        if "bgp" in t:
            tasks = self._parse_bgp(raw, t, devices)
            if tasks:
                return tasks
        if re.search(r"(?<![a-z])rip(?![a-z])", t) or "rip协议" in t:
            tasks = self._parse_rip(raw, t, devices)
            if tasks:
                return tasks
        if "isis" in t or "is-is" in t:
            tasks = self._parse_isis(raw, t, devices)
            if tasks:
                return tasks

        # 4) OSPF
        if "ospf" in t:
            return self._parse_ospf(raw, t, devices)

        # 5) 静态路由
        if "静态路由" in raw or "静态路" in raw or "route-static" in t:
            return self._parse_static_route(raw, t, devices)

        # 6) VLAN 三层接口（SVI / 网关）
        if self._is_vlanif(t) and devices:
            return self._parse_vlanif(raw, t, devices[0])

        # 6.5) 单臂路由 / dot1q 子接口
        if self._is_subinterface(t) and devices:
            subs = self._parse_subinterface(raw, t, devices[0], iface)
            if subs:
                return subs

        # 7) 接口配置（Trunk / Access / Hybrid / IP）
        if iface and devices:
            return [self._parse_interface(raw, t, devices[0], iface)]

        # 8) 创建 VLAN
        if self._is_vlan_create(t) and devices:
            vids = self._extract_vlans(raw)
            if vids:
                return [self._task(devices[0], "config_vlan", {"vlan_id": vids})]

        return []

    # ------------------------------------------------------------------
    # 各意图的解析
    # ------------------------------------------------------------------
    def _parse_interface(self, raw: str, t: str, device: str,
                         iface: str) -> Dict[str, Any]:
        params: Dict[str, Any] = {"interface": iface}

        link_type = self._extract_link_type(t)
        if link_type:
            params["link_type"] = link_type

        vids = self._extract_vlans(raw)

        if link_type == "trunk":
            if vids:
                params["allowed_vlans"] = vids
        elif link_type == "access":
            if vids:
                params["default_vlan"] = vids[0]
        elif vids:
            # 未说链路类型但提到了 VLAN → 按接入处理
            params["default_vlan"] = vids[0]

        pvid = self._extract_pvid(raw, t)
        if pvid and link_type == "trunk":
            params["pvid"] = pvid

        ip, prefix = self._extract_ip(raw)
        if ip:
            params["ip"] = ip
            if prefix:
                params["mask"] = prefix

        desc = self._extract_description(raw)
        if desc:
            params["description"] = desc

        return self._task(device, "config_interface", params)

    def _parse_vlanif(self, raw: str, t: str, device: str) -> List[Dict[str, Any]]:
        vids = self._extract_vlans(raw)
        if not vids:
            m = re.search(r"vlan\s*(\d+)", t)
            if m:
                vids = [int(m.group(1))]
        if not vids:
            return []
        params: Dict[str, Any] = {"vlan_id": vids[0]}
        ip, prefix = self._extract_ip(raw)
        if ip:
            params["ip"] = ip
            if prefix:
                params["mask"] = prefix
        return [self._task(device, "config_vlanif", params)]

    def _parse_subinterface(self, raw: str, t: str, device: str,
                            iface: Optional[str]) -> List[Dict[str, Any]]:
        """解析单臂路由 / dot1q 子接口

        典型输入：
            在R1的G0/0/1接口配置子接口分别是2和3，ip分别是
            192.168.2.254/24，192.168.3.254/24，分别封装Dot1q vlan2、3
            实现VLAN间互访（单臂路由）

        输出：单个任务，`sub_interfaces` 为按下标配对好的条目列表。
        """
        if not iface:
            return []

        base = iface
        preset_sub: Optional[int] = None
        if "." in iface:
            root, suffix = iface.rsplit(".", 1)
            if suffix.isdigit():
                base, preset_sub = root, int(suffix)

        vids = self._extract_vlans(raw)
        ips = self._extract_ip_list(raw)
        explicit_ids = self._extract_sub_ids(raw)

        if preset_sub is not None:
            # 接口名已带 .N（如 G0/0/1.2），以它为准；
            # 只有当用户另外明确列了子接口号时才追加，避免凭空多生成一条。
            sub_ids = [preset_sub] + [s for s in explicit_ids if s != preset_sub]
        elif explicit_ids:
            sub_ids = explicit_ids
        else:
            # 子接口号未给出时，惯例用 VLAN ID 作为子接口号
            sub_ids = list(vids)

        n = max(len(sub_ids), len(vids), len(ips))
        if n == 0:
            return []

        entries: List[Dict[str, Any]] = []
        for i in range(n):
            entry: Dict[str, Any] = {}
            sid = sub_ids[i] if i < len(sub_ids) else None
            vid = vids[i] if i < len(vids) else sid
            if vid is None:
                vid = sid
            if vid is None:
                continue
            entry["vid"] = vid
            if sid is not None and sid != vid:
                entry["sub_id"] = sid
            if i < len(ips):
                ip, prefix = ips[i]
                entry["ip"] = ip
                if prefix:
                    entry["mask"] = prefix
            entries.append(entry)

        if not entries:
            return []

        return [self._task(device, "config_subinterface",
                           {"interface": base, "sub_interfaces": entries})]

    def _parse_bgp(self, raw: str, t: str,
                   devices: List[str]) -> List[Dict[str, Any]]:
        if not devices:
            return []
        m = re.search(r"bgp\s*(\d+)", t)
        if not m:
            return []
        params: Dict[str, Any] = {"as_number": int(m.group(1))}
        m = re.search(r"router[ -]?id\s*[:：]?\s*(\d{1,3}(?:\.\d{1,3}){3})", t)
        if m:
            params["router_id"] = m.group(1)
        # 邻居 2.2.2.2 AS 65002 / 对端2.2.2.2，AS号65002
        m = re.search(r"(?:邻居|对端|peer)\s*(\d{1,3}(?:\.\d{1,3}){3})\s*(?:,|，|\s)*"
                      r"(?:as(?:号|号码)?\s*)?(\d{1,5})", t)
        if m:
            params["peer"] = m.group(1)
            params["peer_as"] = int(m.group(2))
        nets = re.findall(r"\d{1,3}(?:\.\d{1,3}){3}/\d{1,2}", raw)
        if nets:
            params["networks"] = nets
        return [self._task(dev, "config_bgp", dict(params)) for dev in devices]

    def _parse_rip(self, raw: str, t: str,
                   devices: List[str]) -> List[Dict[str, Any]]:
        if not devices:
            return []
        m = re.search(r"(?<![a-z])rip\s*(\d+)?", t)
        params: Dict[str, Any] = {"process": int(m.group(1)) if m and m.group(1) else 1,
                                  "version": 2}
        nets = [f"{ip}/{prefix}" for ip, prefix in self._extract_ip_list(raw) if prefix]
        if nets:
            params["networks"] = nets
        if "关闭自动汇总" in raw or "不自动汇总" in raw:
            params["undo_summary"] = True
        return [self._task(dev, "config_rip", dict(params)) for dev in devices]

    def _parse_isis(self, raw: str, t: str,
                    devices: List[str]) -> List[Dict[str, Any]]:
        if not devices:
            return []
        m = re.search(r"\bisis\s*(\d+)?", t)
        net = re.search(r"\b[0-9A-Fa-f]{4}(?:\.[0-9A-Fa-f]{4}){2,6}\.[0-9A-Fa-f]{2}\b", raw)
        if not net:
            return []
        params: Dict[str, Any] = {
            "process": int(m.group(1)) if m and m.group(1) else 1,
            "network_entity": net.group(0),
        }
        if "level-1-2" in t or "level1-2" in t:
            params["is_level"] = "level-1-2"
        elif "level-2" in t or "level2" in t:
            params["is_level"] = "level-2"
        return [self._task(dev, "config_isis", dict(params)) for dev in devices]

    @staticmethod
    def _is_wlan(t: str) -> bool:
        return any(k in t for k in ("wlan", "ssid", "vap", "无线", "ap组",
                                    "安全模板", "capwap"))

    def _parse_wlan(self, raw: str, t: str,
                    devices: List[str]) -> List[Dict[str, Any]]:
        """解析 AC 上常见 WLAN 配置；AP 绑定任务的下发目标始终是 AC。"""
        if not devices:
            return []
        # 在“AC1上把AP1加入g1”中，AC1 是首个设备，AP1 只是被管理对象。
        device = devices[0]
        tasks: List[Dict[str, Any]] = []

        # AP 加入 AP 组
        if "ap组" in t or "ap组" in t:
            m = re.search(r"(?:把|将)?\s*(AP\d+)\s*(?:加入|归入|分配到|关联到)\s*(?:AP组)?\s*([A-Za-z0-9_-]+)",
                          raw, re.I)
            if m:
                tasks.append(self._task(device, "config_ap_binding", {
                    "ap_name": m.group(1), "ap_group": m.group(2),
                }))

        # SSID 模板
        m = re.search(r"(?:创建|配置|新建)\s*(?:一个)?\s*SSID(?:模板)?\s*(?:名称为|名为|名称是|为|:：)?\s*([^，。；,;]+)",
                      raw, re.I)
        if m:
            name = m.group(1).strip().strip("「」\"' ")
            # 若后面紧接“并/且/VAP”，只取第一个词，避免把后续任务吞进 SSID
            name = re.split(r"(?:并|且|然后|同时)", name)[0].strip()
            if name:
                tasks.append(self._task(device, "config_wlan_ssid", {"name": name}))

        # VAP 模板
        m = re.search(r"VAP(?:模板)?\s*([A-Za-z0-9_-]+)", raw, re.I)
        vap_prefix = raw[:m.start()] if m else ""
        vap_is_reference = bool(m and re.search(r"(?:将|把|应用|引用|绑定)\s*$", vap_prefix))
        if m and not vap_is_reference:
            params: Dict[str, Any] = {"name": m.group(1)}
            ssid = re.search(r"(?:绑定|引用)\s*SSID(?:模板)?\s*([A-Za-z0-9_-]+)", raw, re.I)
            if ssid:
                params["ssid_profile"] = ssid.group(1)
            vlan = re.search(r"业务\s*VLAN\s*(\d+)", raw, re.I)
            if vlan:
                params["service_vlan"] = int(vlan.group(1))
            sec = re.search(r"安全模板\s*([A-Za-z0-9_-]+)", raw, re.I)
            if sec:
                params["security_profile"] = sec.group(1)
            if "隧道转发" in raw:
                params["forward_mode"] = "tunnel"
            elif "直接转发" in raw:
                params["forward_mode"] = "direct"
            tasks.append(self._task(device, "config_vap_profile", params))

        # AP 组
        m = re.search(r"(?:创建|配置|新建)?\s*AP组\s*([A-Za-z0-9_-]+)", raw, re.I)
        group_prefix = raw[:m.start()] if m else ""
        group_is_binding_target = bool(m and re.search(r"(?:加入|归入|分配到|关联到)\s*$", group_prefix))
        if m and not group_is_binding_target:
            params = {"name": m.group(1)}
            vap = re.search(r"(?:应用|引用|绑定)\s*VAP模板\s*([A-Za-z0-9_-]+)", raw, re.I)
            if vap:
                params["vap_profile"] = vap.group(1)
            radio = re.search(r"radio\s*(\d+|all)", raw, re.I)
            if radio:
                params["radio"] = radio.group(1).lower()
            tasks.append(self._task(device, "config_ap_group", params))

        # 安全模板
        m = re.search(r"(?:创建|配置|新建)\s*安全模板\s*([A-Za-z0-9_-]+)", raw, re.I)
        if m:
            params = {"name": m.group(1)}
            if "开放" in raw:
                params["security_policy"] = "open"
            elif "wpa-wpa2" in t or "wpa2-wpa" in t:
                params["security_policy"] = "wpa-wpa2"
            elif "wpa3" in t:
                params["security_policy"] = "wpa3-sae"
            elif "wpa2" in t:
                params["security_policy"] = "wpa2"
            elif "wpa" in t:
                params["security_policy"] = "wpa"
            pwd = re.search(r"(?:密码|密钥|PSK)\s*(?:为|是|:：)?\s*([^\s，。；,;]+)", raw, re.I)
            if pwd:
                params["key"] = pwd.group(1).strip("「」\"'")
            tasks.append(self._task(device, "config_security_profile", params))

        # 模板引用有依赖顺序：SSID/安全模板 → VAP → AP 组 → AP 绑定。
        priority = {
            "config_wlan_ssid": 0,
            "config_security_profile": 1,
            "config_vap_profile": 2,
            "config_ap_group": 3,
            "config_ap_binding": 4,
        }
        tasks.sort(key=lambda task: priority.get(task.get("action"), 99))
        return tasks

    def _parse_ospf(self, raw: str, t: str,
                    devices: List[str]) -> List[Dict[str, Any]]:
        if not devices:
            return []
        m = re.search(r"ospf\s*(\d+)", t)
        process = int(m.group(1)) if m else 1
        m = re.search(r"area\s*(\d+)", t)
        area = int(m.group(1)) if m else 0

        ips = re.findall(r"(\d{1,3}(?:\.\d{1,3}){3})(?:/(\d{1,2}))?", raw)
        network = ""
        for ip, prefix in ips:
            if prefix:
                network = f"{ip}/{prefix}"
                break

        params: Dict[str, Any] = {"process": process, "area": area}
        if network:
            params["network"] = network

        # 多设备时每台各生成一个任务（网段无法逐台区分，统一沿用）
        return [self._task(d, "config_ospf", dict(params)) for d in devices]

    def _parse_static_route(self, raw: str, t: str,
                            devices: List[str]) -> List[Dict[str, Any]]:
        if not devices:
            return []
        cidr = re.search(r"(\d{1,3}(?:\.\d{1,3}){3})\s*/\s*(\d{1,2})", raw)
        ips = re.findall(r"\d{1,3}(?:\.\d{1,3}){3}", raw)

        params: Dict[str, Any] = {}
        if cidr:
            params["destination"] = cidr.group(1)
            params["mask"] = int(cidr.group(2))
            rest = [ip for ip in ips if ip != cidr.group(1)]
            if rest:
                params["next_hop"] = rest[0]
        elif len(ips) >= 2:
            params["destination"], params["next_hop"] = ips[0], ips[1]
        else:
            return []

        return [self._task(devices[0], "config_static_route", params)]

    # ------------------------------------------------------------------
    # 抽取工具
    # ------------------------------------------------------------------
    def _extract_devices(self, raw: str) -> List[str]:
        """抽取指令中的设备名（按原文出现顺序去重）

        先剥离接口片段，避免把 G0/0/1 里的 G 误当设备；
        再收集所有"字母+数字"独立标识，并排除 vlan10 / area0 等非设备词。
        这样 "在R1和R2之间配置OSPF" 能同时得到 [R1, R2]。
        """
        cleaned = _IFACE_FULL_RE.sub(" ", raw)
        cleaned = _IFACE_VLANIF_RE.sub(" ", cleaned)

        found: List[str] = []
        # 注意：不能用 \b —— 中文也算 \w，中英文之间不存在词边界。
        # 这里用显式的「前后不是 ASCII 字母/数字」断言。
        pattern = rf"(?<![A-Za-z0-9])([A-Za-z]{{1,5}}\d{{1,3}})(?![A-Za-z0-9])"
        for m in re.finditer(pattern, cleaned):
            d = m.group(1)
            if self._is_device_token(d) and d not in found:
                found.append(d)
        return found

    @staticmethod
    def _is_device_token(token: str) -> bool:
        """排除 vlan10 / area0 / ospf1 等非设备标识"""
        low = token.lower()
        blocked = ("vlan", "area", "ospf", "bgp", "acl", "rip", "isis", "ge", "eth",
                   "ssid", "vap", "wlan", "capwap", "radio", "dhcp", "vrrp")
        if any(low.startswith(b) for b in blocked):
            return False
        # 设备名习惯首字母大写（R1 / S1 / AR2）
        return token[0].isupper() or token[0].isdigit()

    def _extract_interface(self, raw: str) -> Optional[str]:
        m = _IFACE_VLANIF_RE.search(raw)
        if m:
            return re.sub(r"\s+", "", m.group(1))
        m = _IFACE_FULL_RE.search(raw)
        if m:
            return re.sub(r"\s+", "", m.group(1))
        return None

    @staticmethod
    def _extract_link_type(t: str) -> Optional[str]:
        if "trunk" in t or "干道" in t:
            return "trunk"
        if "hybrid" in t or "混合" in t:
            return "hybrid"
        if "access" in t or "接入" in t:
            return "access"
        return None

    def _extract_vlans(self, raw: str) -> List[int]:
        """抽取指令中的 VLAN 号（"允许vlan2、3通过" → [2, 3]）"""
        ids: List[int] = []
        # 匹配 vlan 关键字之后的一段数字/分隔符
        for m in re.finditer(r"vlan\s*([0-9][0-9,，、\-~至到\s]*)", raw, re.IGNORECASE):
            ids.extend(self._vlan._parse_vlan_ids(m.group(1)))
        # 形如 "VLAN 10 的网关" / "创建VLAN10"
        for m in re.finditer(r"vlan\s*(\d+)", raw, re.IGNORECASE):
            ids.append(int(m.group(1)))
        seen: List[int] = []
        for v in ids:
            if 0 < v <= 4094 and v not in seen:
                seen.append(v)
        return sorted(seen)

    @staticmethod
    def _extract_pvid(raw: str, t: str) -> Optional[int]:
        m = re.search(r"pvid\s*(?:为|是|=)?\s*(?:vlan)?\s*(\d+)", t)
        return int(m.group(1)) if m else None

    def _extract_ip_list(self, raw: str) -> List[Tuple[str, Optional[int]]]:
        """按出现顺序抽取全部 IP（含可选的 /前缀），并排除掩码形态的串"""
        out: List[Tuple[str, Optional[int]]] = []
        for m in re.finditer(r"(\d{1,3}(?:\.\d{1,3}){3})(?:\s*/\s*(\d{1,2}))?", raw):
            ip = m.group(1)
            prefix = int(m.group(2)) if m.group(2) else None
            if prefix is None and re.fullmatch(
                r"255(?:\.255)*\.0", ip
            ):
                continue  # 这是子网掩码，不是地址
            if any(ip == seen for seen, _ in out):
                continue
            out.append((ip, prefix))
        return out

    def _extract_sub_ids(self, raw: str) -> List[int]:
        """抽取「子接口分别是2和3」里的子接口号"""
        m = re.search(
            r"子接口\s*(?:分别|依次)?\s*(?:是|为|:|：)?\s*"
            r"([0-9][0-9,，、和及与\-~至到\s]*)",
            raw,
        )
        if not m:
            m = re.search(r"子接口\s*(\d+)", raw)
            return [int(m.group(1))] if m else []
        s = m.group(1)
        for sep in ("和", "及", "与"):
            s = s.replace(sep, ",")
        return self._vlan._parse_vlan_ids(s)

    @staticmethod
    def _is_subinterface(t: str) -> bool:
        return any(k in t for k in ("子接口", "单臂路由", "dot1q", "802.1q"))

    @staticmethod
    def _extract_ip(raw: str) -> Tuple[Optional[str], Optional[int]]:
        m = re.search(r"(\d{1,3}(?:\.\d{1,3}){3})\s*/\s*(\d{1,2})", raw)
        if m:
            return m.group(1), int(m.group(2))
        m = re.search(r"(\d{1,3}(?:\.\d{1,3}){3})\s+(?:掩码|子网掩码)?\s*(255\.\d{1,3}\.\d{1,3}\.\d{1,3})", raw)
        if m:
            return m.group(1), None
        m = re.search(r"(\d{1,3}(?:\.\d{1,3}){3})", raw)
        if m:
            return m.group(1), None
        return None, None

    @staticmethod
    def _extract_description(raw: str) -> Optional[str]:
        m = re.search(r"描述\s*(?:为|是|:|：)\s*[「\"']?([^，。；,;]+)[」\"']?", raw)
        return m.group(1).strip() if m else None

    @staticmethod
    def _is_show(t: str) -> bool:
        if not any(k in t for k in ("查看", "显示", "查询", "show", "看一")):
            return False
        # 含明确配置动词时视为配置意图；"查看/查询…配置"仍属于查询。
        if any(k in t for k in ("设为", "设置", "改为", "创建", "新建", "加入", "允许", "下发")):
            return False
        return True

    @staticmethod
    def _show_command(t: str) -> Optional[str]:
        t = t.replace("is-is", "isis")
        for key, cmd in _SHOW_MAP:
            if key in t:
                return cmd
        return "display current-configuration"

    @staticmethod
    def _is_vlanif(t: str) -> bool:
        return any(k in t for k in ("vlanif", "svi", "三层接口", "网关", "网关地址"))

    @staticmethod
    def _is_vlan_create(t: str) -> bool:
        if not any(k in t for k in ("创建", "新建", "添加", "划分", "批量")):
            return False
        return "vlan" in t

    @staticmethod
    def _task(device: str, action: str, params: Dict[str, Any]) -> Dict[str, Any]:
        return {
            "device": device,
            "action": action,
            "parameters": params,
            "parsed_by": "rule",
        }
