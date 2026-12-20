# Disassembly and data flow

Disassembly comes from dejennings; opcode tables, semantics, data flow, successors and
computed-jump resolution from cloudchaymber; coverage, run facts and their certification from
awhbitahl; the C64 memory map from vagrant-moses; PSID handling from pysidtracker. A capability
they lack is added there, not written in this repository (deity-informant `docs/stack.md`).

| Need | Use |
|---|---|
| Listing of a PSID's init and play code, computed transfers resolved | `jennings-handler dis PSID --run [--song N] [--frames N \| --songlengths DOCUMENTS/Songlengths.md5] [--synth]`: the run's observed facts as the oracle, darc-cyty's extents of play's certified facts, `--synth` synth's sides; `--no-prune` keeps the sides the run never took. For a tune whose play runs several times a frame, give its documented length in frames with `--frames` (jennings-handler#58) |
| The same listing inside a tool | `tools/disasm.py` `listing(data, frames, song)` (a `dejennings.descend` of init, play and their `JMP` slots, the coverage of the play calls, `coverage(...)`, as its oracle) |
| A listing, cross-references, byte search or a trace from the command line | `dejennings dis`, `dejennings xref`, `dejennings find`, `dejennings info`, `dejennings trace` |
| A recursive descent of a memory image from entries | `dejennings.descend(mem, entries, oracle=, extents=)` (a `dejennings.Listing`: instructions, byte classes, labels, rows, resolutions, unreachable sides) |
| A linear sweep of an address range | `dejennings.linear(mem, lo, hi, names=)` |
| One instruction's text and length | `dejennings.insn_text(mem, pc, upper=)` |
| The image after init (init may unpack or scatter data) | `pysidtracker.disasm.image_after_init(image, subtune=)` |
| Opcode mnemonic and addressing mode | `cloudchaymber.isa.OPCODES[op]` |
| Cycles and page-cross penalty of an opcode | `cloudchaymber.isa.CYCLES[op]`, `cloudchaymber.isa.EXTRA[op]` |
| An instruction's P-Code | `cloudchaymber.isa.lift(mem, pc)` |
| What an opcode reads, writes, loads and stores; its control kind and value class | `cloudchaymber.flow.semantics.role(op)` |
| What each register, flag and byte an instruction sets depends on | `cloudchaymber.flow.semantics.instance(op, loads, stores, operands)`; `operands` maps self-modified operand bytes to the locations they come from |
| Successors of an instruction | `cloudchaymber.flow.graph.successors(mem, pc)` |
| Bytes of the instructions starting at a mask of addresses | `cloudchaymber.flow.graph.instruction_bytes(mem, starts)` |
| Operand bytes of the branches, jumps and calls starting at a mask of addresses | `cloudchaymber.flow.graph.control_operands(mem, starts)` |
| Opcodes that never continue at the next instruction (exits, JAMs, `JMP`) | `cloudchaymber.flow.graph.STOPS` |
| Repeated straight-line code (unrolled copies) | `cloudchaymber.flow.graph.copies(graph, mem, keys)` |
| The words of a hand-written split jump table | `cloudchaymber.vsa.resolve.split_table(mem, lo, hi, n, stride=, high=)` |
| Unrun code and the branch sides the code never takes | `cloudchaymber.frontier` (`frontier.unreachable`) |
| A subroutine under coverage, a byte counting for polls | `awhbitahl.coverage.call(mpu, addr, a, max_steps=, counter=(address, steps))` |
| Branches a coverage run saw go one way | `tools/disasm.py` `one_way(data, cov)` |
| Play's certified run facts from every song's start state | `awhbitahl.runfacts.certify(states, pc, volatile)` (`tools/transliterate.py` `play_facts`) |
| Synthetic facts for the code no song runs | `awhbitahl.synth.synth(states, pc, volatile, facts, **darc_cyty.cells.synth_bounds(layout))` (`tools/transliterate.py` `play_synthetic`) |
| Table extents, overruns, song data and mirrors | `darc_cyty.extents.Layout` (the lift's `Program.extents`) |
| The ROMs a CPU port value maps; I/O, volatile and vector addresses | `vagrant_moses.memmap` (`rom_ranges(port)`, `VOLATILE`, `IO_BASE`, `IO_LAST`) |
| A PSID's header, image and 64 KiB memory | `pypsid.parse_sid_header(data)`, `pysidtracker.image.SidImage.from_sid(data)` (`.load`, `.image`, `.mem`); `tools/sidtrace.py` `psid_parts(data)` gives `(load, init, play, image)` |
| A PSID file from its fields | `pypsid.write_psid(load=, init=, play=, image=, ...)`; `SidHeader.replace(**fields).to_bytes()` |
| An ACME symbol list | `jennings.acme.read_symbol_list(text)` |
| Facts of a lift: instruction starts, address sets per access, stores, computed jump targets, register value sets, reaching definitions | the deity-informant `Program` `cgen.lift` returns: `starts`, `addr_sets`, `stores`, `jumps`, `regs`, `pdefs`; `tools/transliterate.py` lifts with play's certified run facts as its proof |
| Per-opcode roles in the lift | `tools/opclass.py` |
| Procedure graphs and loop kinds | `tools/passes.py` ([passes.md](passes.md)) |
| A reference decompilation | `tools/ghidra_ref.py` ([ghidra_ref.md](ghidra_ref.md)) |
