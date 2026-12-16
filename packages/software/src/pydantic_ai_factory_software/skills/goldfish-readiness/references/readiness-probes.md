# Implementation Readiness Probes

Run these five probes on every software `Design`:

1. **Path audit:** For every `modify` or `delete` entry in `changes`, confirm the file exists at the exact repository-relative path. For every `create` entry, confirm it does not already exist.
2. **Symbol audit:** Open each cited existing file and verify every referenced class, function, endpoint, config key, and schema field exists with the described signature.
3. **Interface audit:** For every new or changed API, function, CLI flag, or schema, confirm exact name, parameter types, return type, and error cases are stated.
4. **Step dependency audit:** Trace `steps` in order; verify no step imports or calls something created in a later step, and that every file in `changes` appears in at least one step.
5. **Oracle audit:** For every behaviour change and acceptance criterion, confirm there is a concrete verification check that fails before the change and passes after.
