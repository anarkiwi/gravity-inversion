# Disassembly and data flow

Opcode tables and lifting come from cloudchaymber; data flow, coverage and certified facts from awhbitahl;
the disassembler from jennings; PSID handling from pysidtracker. A capability they lack is added there, not written in this repository.

| Need | Use |
|---|---|
| Listing of a PSID's init and play code, computed transfers resolved through constant tables | `tools/disasm.py PSID OUT [--frames N \| --hvsc ROOT] [--song S]` (`awhbitahl.coverage.listing.Listing` over a coverage run; writes `OUT` and its `.jcov` sidecar) |
| Rows of an address range of a SID image, init/play labelled | `pysidtracker.disasm.disassemble(image, start, end, entry_labels(image))` |
| The image after init (init may unpack or scatter data) | `pysidtracker.disasm.image_after_init(image, subtune=)` |
| One instruction's text and length | `jennings.disassembler.Disassembler(MPU(memory=mem), AddressParser()).instruction_at(pc)` |
| A listing or cross-references from the command line | `jennings dis`, `jennings xref` |
| Opcode mnemonic and addressing mode | `cloudchaymber.isa.OPCODES[op]` |
| What each register, flag and byte an instruction sets depends on | `awhbitahl.dataflow.flow(mem, pc, loads, stores, operands)`; `operands` maps self-modified operand bytes to the locations they come from |
| An instruction's P-Code | `cloudchaymber.isa.lift(mem, pc)` |
| Successors of an instruction | `awhbitahl.coverage.cfg.successors(mem, pc)` |
| Bytes of the instructions starting at a mask of addresses | `awhbitahl.coverage.cfg.instruction_bytes(mem, starts)` |
| Operand bytes of the branches, jumps and calls starting at a mask of addresses | `awhbitahl.coverage.cfg.control_operands(mem, starts)` |
| Opcodes that never continue at the next instruction (exits, JAMs, `JMP`) | `awhbitahl.coverage.cfg.STOPS` |
| The words of a hand-written split jump table | `awhbitahl.resolve.split_table(mem, lo, hi, n, stride=, high=)`; `Listing.disassemble(..., tables=)` decodes from them |
| Each data access of a call with its base address (an indexed access's operand, `(zp),Y`'s pointer) | `NativeMPU.run_to_rts_accesses(pc, acc, max_cycles, remap, bases=True)` |
| The ROMs a CPU port value maps | `vagrant_moses.memmap.rom_ranges(port)` |
| Branches a coverage run saw go one way | `awhbitahl.coverage.cfg.one_way(cov, mem)` |
| A subroutine under coverage, a byte counting for polls | `awhbitahl.coverage.call(mpu, addr, a, max_steps=, counter=(address, steps))` |
| Cycles and page-cross penalty of an opcode | `cloudchaymber.isa.CYCLES[op]`, `cloudchaymber.isa.EXTRA[op]` |
| A PSID's header, image and 64 KiB memory | `pysidtracker.header.parse_sid_header(data)`, `pysidtracker.image.SidImage.from_sid(data)` (`.load`, `.image`, `.mem`); `tools/sidtrace.py` `psid_parts(data)` gives `(load, init, play, image)` |
| A PSID file from its fields | `pysidtracker.header.write_psid(load=, init=, play=, image=, ...)`; `SidHeader.replace(**fields).to_bytes()` |
| An ACME symbol list | `jennings.acme.read_symbol_list(text)` |
| Facts of a lift: instruction starts, address sets per access, stores, computed jump targets, register value sets, reaching definitions | the deity-informant `Program` `cgen.lift` returns: `starts`, `addr_sets`, `stores`, `jumps`, `regs`, `pdefs`; `tools/transliterate.py` lifts with play's certified run facts (`play_facts`, deity-informant's `runfacts.certify`) as its proof |
| Per-opcode roles in the lift | `tools/opclass.py` |
| Repeated code, JSR targets, fall-through entries | `tools/copies.py` |
| Procedure graphs and loop kinds | `tools/passes.py` ([passes.md](passes.md)) |
| A reference decompilation | `tools/ghidra_ref.py` ([ghidra_ref.md](ghidra_ref.md)) |
