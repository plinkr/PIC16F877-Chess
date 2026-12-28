#!/usr/bin/env python3
"""Translate the firmware to C, so that the web version does not interpret it.

    translate.py main.hex > firmware.c

Every subroutine of the PIC becomes a function of C. pic.c includes the result, and its interpreter
runs whatever is not here. Both do the same in the same cycles.

A function stops in the middle when the time of run() ends. All the functions that called it return
then too, and the next run() goes on from the program counter and the stack of the PIC. For that, each
subroutine has a second version, resume_*, that can start at the points where it can stop.
"""

import sys
from collections import defaultdict
from collections.abc import Callable

INDF, PCL, STATUS, FSR, PORTB, PCLATH = 0, 2, 3, 4, 6, 0x0A
# Reading these does more than reading the memory: see read_register() in pic.c.
READS = {PORTB, 0x0C, 0x0E, 0x0F, 0x1A}
# The same for write_register() and the EEPROM.
WRITES = {0x07, 0x19, 0x18C}
COMMON = {STATUS, FSR, PCLATH, 0x0B}  # the same in every bank
ALL = 0b1111  # any of the four banks, or pages

# Sets of banks and pages, and W if it is known.
type State = tuple[int, int, int | None]
type Flow = Callable[[int, State, set[int]], None]


def load(path: str) -> list[int]:
    rom = [0x3FFF] * 8192
    base = 0
    with open(path) as file:
        for line in file:
            data = bytes.fromhex(line.strip()[1:])
            address = data[1] << 8 | data[2]
            if data[3] == 4:
                base = data[4] << 8 | data[5]
            if data[3] == 0 and not base:
                for i in range(0, data[0], 2):
                    if (address + i) // 2 < len(rom):
                        rom[(address + i) // 2] = data[4 + i] | data[5 + i] << 8
    return rom


def shift(values: int, bit: int, on: bool) -> int:
    """Set or clear a bit in all the numbers of a set."""
    out = 0
    for n in range(4):
        if values >> n & 1:
            out |= 1 << (n | bit if on else n & ~bit)
    return out


def single(values: int) -> int | None:
    return values.bit_length() - 1 if values.bit_count() == 1 else None


class Firmware:
    def __init__(self, rom: list[int]):
        self.rom: list[int] = rom
        self.states: dict[int, State] = {}
        self.entries: set[int] = {0}
        # Where each subroutine returns to, and -n - 1 for each function n that ends with a jump to it.
        self.callers: defaultdict[int, set[int]] = defaultdict(set)
        self.owners: defaultdict[int, set[int]] = defaultdict(set)
        self.outputs: dict[int, State] = {}
        self.analyze()

    def is_skip(self, op: int) -> bool:
        return op >> 8 in (0x0B, 0x0F) or op >> 11 == 0b11

    def target(self, pc: int, op: int) -> tuple[int, bool]:
        """Where a CALL or a GOTO goes, and whether it is sure."""
        page = single(self.states[pc][1])
        return (pc >> 11 if page is None else page) << 11 | op & 0x7FF, page is not None

    def is_computed(self, op: int) -> bool:
        return op >> 12 == 0 and op & 0xFF == 0x82

    def jump_table(self, pc: int) -> list[int]:
        """The GOTOs and NOPs that follow an ADDWF PCL,F, and what comes next: it jumps to one of them."""
        end = pc + 1
        while self.rom[pc] == 0x0782 and (
            self.rom[end] >> 11 == 0b101 or self.rom[end] == 0
        ):
            end += 1
        return list(range(pc + 1, end + 1)) if end > pc + 1 else []

    def step(self, pc: int) -> tuple[State, list[int]]:
        """The state after an instruction, and the ones that can come next in the same function."""
        op = self.rom[pc]
        banks, pages, w = self.states[pc]
        f, bit = op & 0x7F, op >> 7 & 7
        kind = op >> 12
        if kind == 1:
            on = bool(op >> 10 & 1)
            if op >> 11 == 0b11:
                return (banks, pages, w), [pc + 1, pc + 2]
            if f == STATUS and bit in (5, 6):
                banks = shift(banks, bit - 4, on)
            if f == PCLATH and bit in (3, 4):
                pages = shift(pages, bit - 2, on)
            return (banks, pages, w), [pc + 1]
        if kind == 2:
            return (banks, pages, w), []
        if kind == 3:
            k = op & 0xFF
            code = op >> 8 & 15
            if code < 4:
                return (banks, pages, k), [pc + 1]
            if code < 8:
                return (banks, pages, k), []
            return (banks, pages, None), [pc + 1]
        code, to_file = op >> 8, bool(op & 0x80)
        if op in (0x08, 0x09):
            return (banks, pages, w), []
        if self.is_computed(op):
            return (banks, pages, None), self.jump_table(pc)
        if to_file and f == STATUS:
            banks = 1 << (w >> 5 & 3) if code == 0 and w is not None else ALL
        if to_file and f == PCLATH:
            pages = 1 << (w >> 3 & 3) if code == 0 and w is not None else ALL
        if code and not to_file:
            w = None
        return (banks, pages, w), [pc + 1, pc + 2] if self.is_skip(op) else [pc + 1]

    def analyze(self) -> None:
        work = [0]
        self.states[0] = (1, 1, None)
        self.owners[0] = {0}

        def flow(pc: int, state: State, owners: set[int]) -> None:
            pc &= 0x1FFF
            old = self.states.get(pc)
            if old is None:
                new = state
            else:
                new = (
                    old[0] | state[0],
                    old[1] | state[1],
                    old[2] if old[2] == state[2] else None,
                )
            if new != old or not owners <= self.owners[pc]:
                self.states[pc] = new
                self.owners[pc] |= owners
                work.append(pc)

        while work:
            pc = work.pop()
            op = self.rom[pc]
            owners = set(self.owners[pc])
            state, following = self.step(pc)
            if op >> 12 == 2:
                target, _ = self.target(pc, op)
                if op & 0x800:
                    # A jump to a subroutine is a call in the last position.
                    if target in self.entries and target != 0:
                        self.callers[target] |= {-owner - 1 for owner in owners}
                        flow(target, state, {target})
                        if target in self.outputs:
                            self.leave(owners, self.outputs[target], flow)
                    elif target:
                        flow(target, state, owners)
                    continue
                if target not in self.entries:
                    self.entries.add(target)
                self.callers[target].add(pc + 1)
                flow(target, state, {target})
                if target in self.outputs:
                    flow(pc + 1, self.outputs[target], owners)
                # The return address belongs to the same functions as the call.
                self.owners[pc + 1] |= owners
                continue
            for next_pc in following:
                flow(next_pc, state, owners)
            if not following:  # a return
                self.leave(
                    owners,
                    state if not self.is_computed(op) else (*state[:2], None),
                    flow,
                )

    def leave(self, owners: set[int], state: State, flow: Flow) -> None:
        state = (state[0], state[1], None)
        pending = list(owners)
        while pending:
            owner = pending.pop()
            old = self.outputs.get(owner)
            new = state if old is None else (old[0] | state[0], old[1] | state[1], None)
            if new == old:
                continue
            self.outputs[owner] = new
            for caller in self.callers[owner]:
                if caller < 0:
                    pending.append(-caller - 1)
                else:
                    flow(caller, new, set(self.owners[caller - 1]))


class Writer:
    def __init__(self, firmware: Firmware):
        self.fw: Firmware = firmware
        self.out: list[str] = []

    def body(self, entry: int) -> list[int]:
        """The addresses of a function, without the ones that it calls."""
        fw, seen, work = self.fw, {entry}, [entry]
        while work:
            pc = work.pop()
            op = fw.rom[pc]
            if op >> 12 == 2:
                target, _ = fw.target(pc, op)
                if not op & 0x800:
                    following = [pc + 1]
                else:
                    following = (
                        [] if target in fw.entries and target != entry else [target]
                    )
            else:
                following = fw.step(pc)[1]
            for n in following:
                if n not in seen and n in fw.states:
                    seen.add(n)
                    work.append(n)
        return sorted(seen)

    def address(self, pc: int, f: int) -> int | None:
        """The address in ram[] of a direct operand, or None if the bank is not known."""
        if f >= 0x70 or f in COMMON or f == PCL:
            return f
        bank = single(self.fw.states[pc][0])
        if bank is None:
            return None
        a = f | bank << 7
        return a & 0xFF if f in (1, PORTB) else a

    def read(self, pc: int, f: int) -> str:
        if f == INDF:
            return "READ_INDF()"
        if f == PCL:
            return str(pc + 1 & 0xFF)
        if f == STATUS:
            return "GET_STATUS()"
        if f == FSR:
            return "fsr"
        if f == PCLATH:
            return "pclath"
        a = self.address(pc, f)
        if a is None:
            return f"s.ram[{f} | rp]" if f >= 0x20 else f"READ_ANY({f})"
        return f"READ_REGISTER({a})" if a in READS else f"s.ram[{a}]"

    def write(self, pc: int, f: int, value: str) -> str:
        if f == INDF:
            return f"WRITE_INDF({value});"
        if f == STATUS:
            return f"SET_STATUS({value});"
        if f == FSR:
            return f"fsr = {value};"
        if f == PCLATH:
            return f"pclath = {value};"
        a = self.address(pc, f)
        if a is None:
            return (
                f"s.ram[{f} | rp] = {value};"
                if f >= 0x20
                else f"WRITE_ANY({f}, {value});"
            )
        return (
            f"WRITE_REGISTER({a}, {value});"
            if a in WRITES
            else f"s.ram[{a}] = {value};"
        )

    def can_wait(self, pc: int) -> bool:
        """Whether it reads the buttons, which can stop run()."""
        op = self.fw.rom[pc]
        if op >> 12 not in (0, 1) or op & 0x7F != PORTB or op >> 7 == 1:
            return False
        bank = single(self.fw.states[pc][0])
        return bank is None or not bank & 1

    def points(self, body: list[int]) -> set[int]:
        """Where the function can stop, and so where it has to be able to start."""
        found = {body[0]}
        for pc in body:
            op = self.fw.rom[pc]
            if op >> 12 == 2:
                target, _ = self.fw.target(pc, op)
                if not op & 0x800:
                    found.add(pc + 1)
                elif target <= pc:
                    found.add(target)
            elif self.can_wait(pc):
                found |= {pc + 1, pc + 2}
        return found & set(body)

    def instruction(self, pc: int, entry: int, inside: set[int]) -> str:
        fw, op = self.fw, self.fw.rom[pc]
        f, code, to_file = op & 0x7F, op >> 8, bool(op & 0x80)
        text = "cycles++; "
        stop = "STOP_IF_WAITING({}); " if self.can_wait(pc) else ""

        def jump(target: int) -> str:
            return (
                f"goto L{target:04X};"
                if target in inside
                else f"LEAVE(0x{target:04X});"
            )

        def skip(condition: str) -> str:
            return (
                f"if ({condition}) {{ cycles++; {stop.format(f'0x{pc + 2:04X}')}{jump(pc + 2)} }} "
                f"{stop.format(f'0x{pc + 1:04X}')}"
            )

        if op >> 12 == 2:
            target, sure = fw.target(pc, op)
            check = "" if sure else f"CHECK_PAGE(0x{pc:04X}, {pc >> 11 << 3}); "
            if not op & 0x800:
                if fw.rom[target] == 0x0082:  # a table
                    return f"{check}{text}cycles++; TABLE(0x{pc + 1:04X});"
                return f"{check}{text}cycles++; CALL(0x{pc + 1:04X}, f_{target:04X});"
            if target in fw.entries and target != entry:
                if target == 0:
                    return f"{check}{text}cycles++; LEAVE(0);"
                return f"{check}{text}cycles++; SAVE(); return f_{target:04X}();"
            back = f"STOP_IF_LATE(0x{target:04X}); " if target <= pc else ""
            return f"{check}{text}cycles++; {back}{jump(target)}"
        if op >> 12 == 3:
            k, code = op & 0xFF, op >> 8 & 15
            if code < 4:
                return f"{text}w = {k};"
            if code < 8:
                return f"{text}cycles++; w = {k}; RETURN();"
            action = {
                8: f"w = ZERO(w | {k});",
                9: f"w = ZERO(w & {k});",
                10: f"w = ZERO(w ^ {k});",
            }
            action |= dict.fromkeys((12, 13), f"SUB(w, {k}, w);")
            action |= dict.fromkeys((14, 15), f"ADD(w, w, {k});")
            return text + action[code]
        if op >> 12 == 1:
            bit, action = op >> 7 & 7, op >> 10 & 3
            if f == STATUS:
                name = {0: "c", 1: "dc", 2: "z"}.get(bit)
                if action < 2:
                    if name:
                        return f"{text}{name} = {action};"
                    if bit in (5, 6):
                        mask = 0x80 << bit - 5
                        return f"{text}rp {f'|= {mask}' if action else f'&= {~mask & 0x180}'};"
                    if bit == 7:
                        return f"{text}irp = {0x100 * action};"
                elif name:
                    return text + skip(f"{'' if action == 3 else '!'}{name}")
            value = self.read(pc, f)
            if action == 0:
                return f"{text}v = {value} & {~(1 << bit) & 0xFF}; {self.write(pc, f, 'v')}"
            if action == 1:
                return f"{text}v = {value} | {1 << bit}; {self.write(pc, f, 'v')}"
            return f"{text}v = {value}; {skip(f'{"" if action == 3 else "!"}(v & {1 << bit})')}"

        if op in (0x08, 0x09):
            return f"{text}cycles++; RETURN();"
        if code == 0 and not to_file:
            return text
        if code == 0:
            action = "v = w;"
        elif code == 1:
            action = "v = ZERO(0);"
        else:
            r = self.read(pc, f)
            action = {
                2: f"t = {r}; SUB(v, t, w);",
                3: f"v = ZERO({r} - 1);",
                4: f"v = ZERO({r} | w);",
                5: f"v = ZERO({r} & w);",
                6: f"v = ZERO({r} ^ w);",
                7: f"t = {r}; ADD(v, t, w);",
                8: f"v = ZERO({r});",
                9: f"v = ZERO(~{r});",
                10: f"v = ZERO({r} + 1);",
                11: f"v = ({r} - 1) & 255;",
                12: f"t = {r}; v = t >> 1 | c << 7; c = t & 1;",
                13: f"t = {r}; v = (t << 1 | c) & 255; c = t >> 7;",
                14: f"t = {r}; v = (t << 4 | t >> 4) & 255;",
                15: f"v = ({r} + 1) & 255;",
            }[code]
        text += action + " "
        if to_file and f == PCL:
            cases = "".join(
                f" case 0x{n:04X}: goto L{n:04X};" for n in fw.jump_table(pc)
            )
            if cases:
                text += (
                    f"cycles++; JUMP_TABLE(v); switch (g.pc) {{{cases} }} LEAVE(g.pc);"
                )
                return text
            return f"{text}cycles++; COMPUTED(v);"
        text += self.write(pc, f, "v") if to_file else "w = v;"
        if fw.is_skip(op):
            return f"{text} {skip('!v')}"
        return f"{text} {stop.format(f'0x{pc + 1:04X}')}"

    def function(self, entry: int, body: list[int], points: set[int]) -> None:
        fw, inside = self.fw, set(body)
        resumes = len(points) > 1
        labels = set[int]()
        lines: list[tuple[int, str]] = []
        for pc in body:
            text = self.instruction(pc, entry, inside)
            falls = fw.rom[pc] >> 12 != 2 or not fw.rom[pc] & 0x800
            ends = any(end in text for end in ("RETURN()", "COMPUTED(", "JUMP_TABLE("))
            if falls and (pc + 1 not in inside or ends):
                falls = False
                if not ends:
                    text += f" LEAVE(0x{pc + 1:04X});"
            lines.append((pc, text))
            for word in text.replace(";", " ").split():
                if word.startswith("L") and len(word) == 5 and word[1:].isalnum():
                    try:
                        labels.add(int(word[1:], 16))
                    except ValueError:
                        pass
        names = ("f", "resume") if resumes else ("f",)
        # Nothing calls the start of the program.
        for name in names[1:] if resumes and entry == 0 else names:
            if name == "f":
                self.out.append(f"static int f_{entry:04X}(void) {{\n    LOAD();")
                here = labels
                if body[0] != entry:
                    self.out.append(f"    goto L{entry:04X};")
                    here = labels | {entry}
            else:
                self.out.append(
                    f"static int resume_{entry:04X}(void) {{\n    LOAD();\n    switch (g.pc) {{"
                )
                self.out += [
                    f"    case 0x{pc:04X}: goto L{pc:04X};"
                    for pc in sorted(points | {entry})
                ]
                self.out.append("    default: return 0;\n    }")
                here = labels | points | {entry}
            for pc, text in lines:
                label = f"L{pc:04X}: " if pc in here else ""
                self.out.append(f"    {label}{text}")
            self.out.append("}\n")

    def run(self) -> str:
        fw = self.fw
        bodies = {entry: self.body(entry) for entry in sorted(fw.entries)}
        self.out.append("// Generated by translate.py. Do not edit.")
        self.out += [f"static int f_{entry:04X}(void);" for entry in bodies if entry]
        cases: dict[int, str] = {}
        for entry, body in bodies.items():
            points = self.points(body) | {entry}
            points = {p for p in points if p in body}
            self.function(entry, body, points)
            name = f"resume_{entry:04X}" if len(points) > 1 else f"f_{entry:04X}"
            for pc in points:
                if pc not in cases or pc == entry:
                    cases[pc] = name
        self.out.append("// Goes on from g.pc. Returns 0 if only the interpreter can.")
        self.out.append("static int resume(void) {\n    switch (g.pc) {")
        groups: defaultdict[str, list[int]] = defaultdict(list)
        for pc, name in cases.items():
            groups[name].append(pc)
        for name, group in groups.items():
            for pc in sorted(group):
                self.out.append(f"    case 0x{pc:04X}:")
            self.out.append(f"        {name}();\n        return 1;")
        self.out.append("    }\n    return 0;\n}")
        return "\n".join(self.out) + "\n"


if __name__ == "__main__":
    sys.setrecursionlimit(10000)
    print(Writer(Firmware(load(sys.argv[1]))).run(), end="")
