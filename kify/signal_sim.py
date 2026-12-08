from dataclasses import dataclass, field
import math
import re
from typing import List, Set

from .config import KifyConfig
from .models import BoardModel, Component


@dataclass
class StressEvent:
    rank: int
    ref: str
    severity: str       # CRITICAL | WARN
    threshold_v: float | None  # None for current/thermal events, which are not voltage-comparable
    reason: str


@dataclass
class PacketTraceReport:
    protocol: str
    payload: str
    rx_status: str = "PASS"  # PASS | WARN | FAIL
    active_nets: Set[str] = field(default_factory=set)
    visited_components: List[str] = field(default_factory=list)
    pull_ups: List[str] = field(default_factory=list)
    pull_downs: List[str] = field(default_factory=list)
    series_resistors: List[str] = field(default_factory=list)
    esd_protections: List[str] = field(default_factory=list)
    diagnostics: List[str] = field(default_factory=list)
    summary_text: str = ""


def classify_net(net: str, board: BoardModel, cfg: KifyConfig) -> str:
    override = cfg.net_classes.get(net)
    if override and override.upper() != "AUTO":
        return override.upper()
    u = net.upper()
    if u in ("GND", "PGND", "AGND", "VSS"):
        return "GND"
    if net in board.power_nets:
        return "POWER_FLAG"
    if any(k in u for k in ("+V_IN", "V_PROTECTED", "+5V", "+3.3V", "+12V", "+24V", "VCC", "VDD", "F1-PAD", "Q1-D", "D_BUCK1", "D3-A", "D5-A")):
        return "POWER_FLAG"
    if "I2C" in u or "SDA" in u or "SCL" in u:
        return "I2C"
    if "UART" in u or "TX" in u or "RX" in u:
        return "UART"
    if "CAN" in u:
        return "CAN"
    if "PWM" in u or "GATE_DRV" in u or "-G)" in u:
        return "PWM"
    if "TACHO" in u or "TCH" in u:
        return "TACHO"
    if "USB_D" in u:
        return "USB"
    if "WDI" in u or "WD_" in u or u == "EN":
        return "WATCHDOG"
    return "SIGNAL"


def _net_tokens(net: str) -> Set[str]:
    return set(re.findall(r"[A-Z0-9]+", net.upper()))


def uart_net_directions(net: str) -> Set[str]:
    tokens = _net_tokens(net)
    directions = set()
    if tokens & {"TX", "TXD"}:
        directions.add("TX")
    if tokens & {"RX", "RXD"}:
        directions.add("RX")
    return directions


def simulated_net_current_a(net: str, board: BoardModel, cfg: KifyConfig) -> float:
    net_class = classify_net(net, board, cfg)
    upper = net.upper()
    if net_class == "GND" or any(name in upper for name in ("V_IN_MAIN", "V_PROTECTED")):
        return max(0.0, cfg.sim_iload_a)
    if net_class != "POWER_FLAG":
        return 0.02
    if net in cfg.rail_currents_a:
        return max(0.0, cfg.rail_currents_a[net])
    return max(0.0, cfg.sim_iload_a)


def _resistor_max_watts(comp: Component) -> float:
    fp = comp.footprint.upper()
    if "2512" in fp:
        return 3.0
    if "1206" in fp:
        return 0.25
    if "0805" in fp:
        return 0.125
    return 0.10  # 0603 / 0402 default


def analyze_stress_failures(board: BoardModel, db, cfg: KifyConfig) -> List[StressEvent]:
    """Screens failures at the current operating point; only voltage thresholds are ordered."""
    raw_events: List[StressEvent] = []
    vin = cfg.sim_vin_v
    iload = cfg.sim_iload_a

    for c in board.components.values():
        nets = {p.net for p in c.pins if p.net}
        v_node = max((board.rail_voltages.get(n, 0.0) for n in nets), default=0.0)
        spec = db.specs.get(c.datasheet_part, {}) if c.datasheet_part else {}

        # 1. Fuse blow
        if c.category == "fuse":
            i_fuse = c.current_rating_a or 8.0
            if iload > i_fuse:
                raw_events.append(StressEvent(0, c.ref, "CRITICAL", None, f"FUSE BLOWN ({iload:.1f}A > {i_fuse:.1f}A)"))

        # 2. TVS breakdown / shorting bus
        if c.category == "tvs_diode":
            v_rwm = spec.get("v_rwm", 26.0)
            v_br = v_rwm * 1.11
            if vin >= v_br:
                raw_events.append(StressEvent(0, c.ref, "CRITICAL", v_br, f"TVS AVALANCHE/SHORT @ {vin:.1f}V (V_BR={v_br:.1f}V)"))
            elif vin > v_rwm:
                raw_events.append(StressEvent(0, c.ref, "WARN", v_rwm, f"TVS leakage ({vin:.1f}V > V_RWM={v_rwm:.1f}V)"))

        # 3. Resistor over-power burnout (P = V^2 / R vs package rating, e.g. 0603 = 0.1W)
        if c.category == "resistor" and c.resistance_ohm and c.resistance_ohm >= 100.0:
            if any("V_IN_MAIN" in n or "V_PROTECTED" in n for n in nets) or ("DZ1" in " ".join(nets)):
                v_drop = max(0.0, vin - (15.0 if "DZ1" in " ".join(nets) else 2.7))
                p_r = (v_drop ** 2) / c.resistance_ohm
                p_max = _resistor_max_watts(c)
                if p_r > p_max:
                    v_pop = math.sqrt(p_max * c.resistance_ohm) + (15.0 if "DZ1" in " ".join(nets) else 2.7)
                    raw_events.append(StressEvent(0, c.ref, "CRITICAL", v_pop, f"RESISTOR BURN ({p_r:.2f}W > {p_max:.2f}W, pops >{v_pop:.0f}V)"))

        # 4. Capacitor dielectric breakdown
        if c.category == "capacitor" and c.voltage_rating_v and v_node > 0:
            if v_node >= c.voltage_rating_v:
                raw_events.append(StressEvent(0, c.ref, "CRITICAL", c.voltage_rating_v, f"CAP BREAKDOWN ({v_node:.1f}V >= {c.voltage_rating_v:.0f}V)"))
            elif v_node >= c.voltage_rating_v * 0.85:
                raw_events.append(StressEvent(0, c.ref, "WARN", c.voltage_rating_v * 0.85, f"Cap >85% rating ({v_node:.1f}V/{c.voltage_rating_v:.0f}V)"))

        # 5. MOSFET Vds breakdown
        if c.category == "mosfet":
            v_ds_max = c.voltage_rating_v or 60.0
            if vin >= v_ds_max:
                raw_events.append(StressEvent(0, c.ref, "CRITICAL", v_ds_max, f"MOSFET Vds BREAKDOWN ({vin:.1f}V >= {v_ds_max:.0f}V)"))

        # 6. IC Abs Max
        v_abs = c.v_abs_max_override or spec.get("v_bus_abs_max") or spec.get("v_in_max")
        if v_abs and v_node >= v_abs:
            raw_events.append(StressEvent(0, c.ref, "CRITICAL", v_abs, f"IC MAGIC SMOKE ({v_node:.1f}V >= {v_abs:.1f}V Abs Max)"))

        # 7. Thermal Over-Temp
        if board.thermal and c.ref in board.thermal.comp_temps:
            tc = board.thermal.comp_temps[c.ref]
            if tc >= cfg.thermal_fail_c:
                raw_events.append(StressEvent(0, c.ref, "CRITICAL", None, f"THERMAL FAILURE ({tc:.1f}°C >= {cfg.thermal_fail_c:.0f}°C)"))

    raw_events.sort(key=lambda e: (
        0 if e.severity == "CRITICAL" else 1,
        e.threshold_v is None,
        e.threshold_v if e.threshold_v is not None else math.inf,
        e.ref,
    ))
    for i, ev in enumerate(raw_events, start=1):
        ev.rank = i
    return raw_events


def simulate_signal_packet(board: BoardModel, cfg: KifyConfig, protocol: str, payload: str) -> PacketTraceReport:
    """Traces a sample packet and verifies RX signal integrity (pull-ups, TX/RX crossover, CAN 120R, ESD)."""
    rep = PacketTraceReport(protocol=protocol, payload=payload)
    all_nets = {p.net for c in board.components.values() for p in c.pins if p.net}

    for n in sorted(all_nets):
        if classify_net(n, board, cfg) == protocol:
            rep.active_nets.add(n)

    # Expand across series damping resistors (<= 500 Ohm)
    expanded = set(rep.active_nets)
    for c in board.components.values():
        if c.category == "resistor" and c.resistance_ohm is not None and c.resistance_ohm <= 500.0:
            cnets = {p.net for p in c.pins if p.net}
            if cnets & rep.active_nets and "GND" not in cnets and not (cnets & set(board.rail_voltages.keys())):
                expanded |= cnets
                rep.series_resistors.append(f"{c.ref} ({c.value})")
    rep.active_nets = expanded

    visited_comps: List[Component] = []
    for c in board.components.values():
        cnets = {p.net for p in c.pins if p.net}
        if not (cnets & rep.active_nets):
            continue
        visited_comps.append(c)
        if c.category == "resistor" and c.resistance_ohm is not None:
            if "GND" in cnets:
                rep.pull_downs.append(f"{c.ref} ({c.value} -> GND)")
            elif cnets & set(board.rail_voltages.keys()):
                rail = next(iter(cnets & set(board.rail_voltages.keys())))
                rep.pull_ups.append(f"{c.ref} ({c.value} -> {rail})")
        elif c.category == "esd_array":
            rep.esd_protections.append(f"{c.ref} ({c.value})")

    rep.visited_components = sorted(f"{c.ref} ({c.value})" for c in visited_comps)

    if not rep.active_nets:
        rep.rx_status = "FAIL"
        rep.diagnostics.append(f"FAIL: No nets assigned to class '{protocol}'. Assign nets in Appearance -> Nets.")
    elif protocol == "I2C":
        valid_pullups = [
            c for c in visited_comps
            if c.category == "resistor"
            and c.resistance_ohm is not None
            and cfg.i2c_pullup_min_ohm <= c.resistance_ohm <= cfg.i2c_pullup_max_ohm
            and any(p.net in board.rail_voltages for p in c.pins)
            and any(p.net in rep.active_nets for p in c.pins)
        ]
        if not valid_pullups:
            rep.rx_status = "FAIL"
            if rep.pull_ups:
                rep.diagnostics.append(
                    f"FAIL: Pull-up value is outside {cfg.i2c_pullup_min_ohm:.0f}.."
                    f"{cfg.i2c_pullup_max_ohm:.0f} Ω ({', '.join(rep.pull_ups)})."
                )
            else:
                rep.diagnostics.append("FAIL: Missing I2C pull-up resistors — RX cannot read logic HIGH.")
        else:
            r_eq = 1.0 / sum(1.0 / c.resistance_ohm for c in valid_pullups if c.resistance_ohm)
            tr_ns = 2.2 * r_eq * cfg.i2c_bus_capacitance_pf * 1e-3
            if tr_ns > cfg.i2c_max_rise_time_ns:
                rep.rx_status = "WARN"
            rep.diagnostics.append(
                f"{'WARN' if tr_ns > cfg.i2c_max_rise_time_ns else 'PASS'}: Pull-ups verified "
                f"({', '.join(c.ref for c in valid_pullups)}). Estimated rise time @"
                f"{cfg.i2c_bus_capacitance_pf:.0f}pF = {tr_ns:.0f} ns "
                f"(limit {cfg.i2c_max_rise_time_ns:.0f} ns)."
            )
        if rep.esd_protections:
            rep.diagnostics.append(f"PASS: ESD protection active ({', '.join(rep.esd_protections)}).")
    elif protocol == "UART":
        tx_nets = [n for n in rep.active_nets if uart_net_directions(n) == {"TX"}]
        rx_nets = [n for n in rep.active_nets if uart_net_directions(n) == {"RX"}]
        ambiguous_nets = [n for n in rep.active_nets if uart_net_directions(n) == {"TX", "RX"}]
        connector_nets = {
            pin.net for comp in visited_comps if comp.category == "connector"
            for pin in comp.pins if pin.net in rep.active_nets
        }
        if ambiguous_nets:
            rep.rx_status = "FAIL"
            rep.diagnostics.append(f"FAIL: UART TX and RX labels share net(s): {', '.join(ambiguous_nets)}.")
        elif tx_nets and rx_nets:
            rep.diagnostics.append("PASS: Separate TX and RX nets detected (no TX-TX short).")
            if connector_nets:
                connector_directions = {
                    direction for net in connector_nets for direction in uart_net_directions(net)
                }
                if {"TX", "RX"} <= connector_directions:
                    rep.diagnostics.append("PASS: Connector exposes both UART directions for TX->RX crossover.")
                else:
                    rep.rx_status = "WARN"
                    rep.diagnostics.append("WARN: UART connector is missing a TX or RX direction.")
            else:
                rep.diagnostics.append("CHECK: Confirm the external peer crosses TX->RX.")
        else:
            rep.rx_status = "WARN"
            rep.diagnostics.append("WARN: Only one UART direction detected (half-duplex or missing TX/RX label).")
        if rep.series_resistors:
            rep.diagnostics.append(f"PASS: Series protection resistors verified ({', '.join(rep.series_resistors)}).")
        if rep.esd_protections:
            rep.diagnostics.append(f"PASS: ESD guard verified ({', '.join(rep.esd_protections)}).")
    elif protocol == "CAN":
        term = [
            c for c in visited_comps
            if c.category == "resistor"
            and c.resistance_ohm
            and 100.0 <= c.resistance_ohm <= 140.0
            and len({
                pin.net for pin in c.pins
                if pin.net and classify_net(pin.net, board, cfg) == "CAN"
            }) == 2
        ]
        if not term:
            rep.rx_status = "WARN"
            rep.diagnostics.append("WARN: No 100..140 Ω resistor connected across two CAN-class nets.")
        elif len(term) == 1:
            rep.rx_status = "WARN"
            rep.diagnostics.append(
                f"WARN: One CAN termination detected ({term[0].ref}); verify the far-end bus termination."
            )
        else:
            rep.diagnostics.append(f"PASS: {len(term)} CAN termination resistors detected.")
    elif protocol == "PWM":
        if not rep.pull_downs:
            rep.rx_status = "WARN"
            rep.diagnostics.append("WARN: Missing MOSFET gate pull-down resistor (floating gate at MCU reset!).")
        else:
            rep.diagnostics.append(f"PASS: Gate pull-downs verified ({', '.join(rep.pull_downs)}).")
    elif protocol == "USB":
        if not rep.esd_protections:
            rep.rx_status = "WARN"
            rep.diagnostics.append("WARN: No external ESD diode array on USB D+/D- lines.")
        else:
            rep.diagnostics.append(f"PASS: USB ESD protection verified ({', '.join(rep.esd_protections)}).")
    elif protocol == "WATCHDOG":
        if rep.pull_downs:
            rep.diagnostics.append(f"PASS: WDI pull-down verified ({', '.join(rep.pull_downs)}).")

    rep.summary_text = "\n".join([
        f"SIGNAL INTEGRITY TEST [{protocol}] — RX STATUS: {rep.rx_status}",
        f"Sample Payload : {payload}",
        f"Active Nets ({len(rep.active_nets)}): {', '.join(sorted(rep.active_nets)) or 'None'}",
        f"Path Devices   : {', '.join(rep.visited_components) or 'None'}",
        f"Pull-Ups       : {', '.join(rep.pull_ups) or 'None'}",
        f"Pull-Downs     : {', '.join(rep.pull_downs) or 'None'}",
        f"Series R       : {', '.join(rep.series_resistors) or 'None'}",
        f"ESD Guard      : {', '.join(rep.esd_protections) or 'None'}",
        "Diagnostics:",
        *[f"  • {d}" for d in rep.diagnostics],
    ])
    return rep