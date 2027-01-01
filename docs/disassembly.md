# Disassembly and data flow

Disassembly comes from dejennings; opcode tables, semantics, data flow, successors and
computed-jump resolution from deity-informant-analysis; coverage, run facts and their certification from
deity-informant-evidence; the C64 memory map from vagrant-moses; PSID handling from pysidtracker. A capability
they lack is added there, not written in this repository (deity-informant `docs/stack.md`).

| Need | Use |
|---|---|
| Listing of init and play, with computed transfers resolved | `jennings-handler dis PSID --run --songlengths ROOT/DOCUMENTS/Songlengths.md5 > OUT`. Select subtunes with repeated one-based `--song N`. For a fixed observation window use `--frames N`. Add `--synth` for synthetic sides or `--no-prune` to retain untaken sides. |
| PSID listing from play coverage in Python | `jennings_handler.playcoverage.listing(data, frames, song)` uses a zero-based song index and counts play calls. Pass `cov=` to reuse an existing coverage map. |
| A listing, cross-references, byte search or a trace from the command line | `dejennings dis`, `dejennings xref`, `dejennings find`, `dejennings info`, `dejennings trace` |
| A recursive descent of a memory image from entries | `dejennings.descend(mem, entries, oracle=, extents=)` (a `dejennings.Listing`: instructions, byte classes, labels, rows, resolutions, unreachable sides) |
| A linear sweep of an address range | `dejennings.linear(mem, lo, hi, names=)` |
| One instruction's text and length | `dejennings.insn_text(mem, pc, upper=)` |
| The image after init (init may unpack or scatter data) | `pysidtracker.disasm.image_after_init(image, subtune=)` |
| Opcode mnemonic and addressing mode | `deity_informant_6502.isa.OPCODES[op]` |
| Cycles and page-cross penalty of an opcode | `deity_informant_6502.isa.CYCLES[op]`, `deity_informant_6502.isa.EXTRA[op]` |
| An instruction's P-Code | `deity_informant_6502.isa.lift(mem, pc)` |
| What an opcode reads, writes, loads and stores; its control kind and value class | `deity_informant_analysis.flow.semantics.role(op)` |
| What each register, flag and byte an instruction sets depends on | `deity_informant_analysis.flow.semantics.instance(op, loads, stores, operands)`; `operands` maps self-modified operand bytes to the locations they come from |
| Successors of an instruction | `deity_informant_analysis.flow.graph.successors(mem, pc)` |
| Bytes of the instructions starting at a mask of addresses | `deity_informant_analysis.flow.graph.instruction_bytes(mem, starts)` |
| Operand bytes of the branches, jumps and calls starting at a mask of addresses | `deity_informant_analysis.flow.graph.control_operands(mem, starts)` |
| Opcodes that never continue at the next instruction (exits, JAMs, `JMP`) | `deity_informant_analysis.flow.graph.STOPS` |
| Repeated straight-line code (unrolled copies) | `deity_informant_analysis.flow.graph.copies(graph, mem, keys)` |
| The words of a hand-written split jump table | `deity_informant_analysis.vsa.resolve.split_table(mem, lo, hi, n, stride=, high=)` |
| Unrun code and the branch sides the code never takes | `deity_informant_analysis.frontier` (`frontier.unreachable`) |
| A subroutine under coverage, a byte counting for polls | `deity_informant_evidence.coverage.call(mpu, addr, a, max_steps=, counter=(address, steps))` |
| Branches a coverage run saw go one way | `jennings_handler.playcoverage.one_way(data, cov)` |
| Play's certified run facts from every song's start state | `deity_informant_evidence.runfacts.certify(states, pc, volatile)` (`sidlifter/transliterate.py` `play_facts`) |
| Synthetic facts for the code no song runs | `deity_informant_evidence.synth.synth(states, pc, volatile, facts, **deity_informant.memory_adapter.cells.synth_bounds(layout))` (`sidlifter/transliterate.py` `play_synthetic`) |
| Table extents, overruns, song data and mirrors | `deity_informant.memory_adapter.extents.Layout` (the lift's `Program.extents`) |
| The ROMs a CPU port value maps; I/O, volatile and vector addresses | `vagrant_moses.memmap` (`rom_ranges(port)`, `VOLATILE`, `IO_BASE`, `IO_LAST`) |
| A PSID's header, image and 64 KiB memory | `pypsid.parse_sid_header(data)`, `pysidtracker.image.SidImage.from_sid(data)` (`.load`, `.image`, `.mem`); `sidlifter/sidtrace.py` `psid_parts(data)` gives `(load, init, play, image)` |
| A PSID file from its fields | `pypsid.write_psid(load=, init=, play=, image=, ...)`; `SidHeader.replace(**fields).to_bytes()` |
| An ACME symbol list | `jennings.acme.read_symbol_list(text)` |
| Facts of a lift: instruction starts, address sets per access, stores, computed jump targets, register value sets, reaching definitions | the deity-informant `Program` `cgen.lift` returns: `starts`, `addr_sets`, `stores`, `jumps`, `regs`, `pdefs`; `sidlifter/transliterate.py` lifts with play's certified run facts as its proof |
| Per-opcode roles in the lift | `sidlifter/opclass.py` |
| Procedure graphs and loop kinds | `sidlifter/passes.py` ([passes.md](passes.md)) |
| A reference decompilation | `sidlifter/ghidra_ref.py` ([ghidra_ref.md](ghidra_ref.md)) |
