# SPDX-License-Identifier: Apache-2.0
"""Build standalone Windows clients from Blood and static LuaJIT without Cargo."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
CORE = ROOT / 'core'
MODULES = 'agent args http request sse stream'.split()
PROJECT = 'chat compact talk cascade screen checks edit editor entries find head output protection read risk search secrets spec'.split()
WINDOWS = 'command jobs sandbox spawn trusted'.split()


def literal(value):
    # Blood interpolates dollar signs even in quoted strings.
    return json.dumps(value, ensure_ascii=False).replace('$', '$$')


def agent_constants(read_only, sandbox=False, outputs=False, network=False, *, create_only=False, replace_only=False):
    native = CORE / 'native'
    specs = json.loads((native / 'tools.json').read_text(encoding='utf-8'))
    allowed = ['read', 'ls', 'find', 'grep']
    if create_only or replace_only:
        if read_only or sandbox or outputs or network or (create_only and replace_only):
            raise ValueError("Invalid assigned-file tool profile.")
        allowed += ['write'] if create_only else ['write', 'edit']
        specs['write']['about'] = 'Create one assigned new file in an existing directory. No overwrites.'
        if replace_only:
            specs['write']['about'] = 'Create an assigned new file or replace an assigned existing file after a complete read in an earlier request.'
            specs['edit']['about'] = 'Precisely edit an assigned existing file after a complete read in an earlier request.'
    elif not read_only:
        allowed += ['edit', 'write']
    if sandbox and not read_only:
        allowed.extend(['bash', 'job'])
    if network:
        allowed.append('fetch')
    groups = {'': allowed}
    if sandbox and not network and not outputs:
        groups['CREW_'] = [name for name in allowed if name != 'job']
    if not read_only and not create_only and not replace_only:
        groups['DIRECT_'] = [*allowed, 'ask_user']
        groups['AUTO_'] = [*groups['DIRECT_'], 'start_intent', 'choose_workflow']
    if read_only:
        groups['INTERVIEW_'] = [*allowed, 'ask_user']
    schema, descriptions = {}, []
    for name in groups.get('AUTO_', groups.get('INTERVIEW_', allowed)):
        tool = specs[name]
        if name == 'bash' and outputs:
            tool['properties']['output'] = dict(type='string', description='One project-relative build directory for this command.')
            tool['about'] += ' Optional output enables writes to one granted build directory for this command.'
        params = dict(type='object', properties=tool['properties'],
                      required=tool.get('required', []), additionalProperties=False)
        fn = dict(name=name, description=tool['about'], parameters=params)
        schema[name] = dict(type='function', function=fn)
        if name not in allowed:
            continue
        descriptions.append('{ name = %s, about = %s }' % (json.dumps(name), json.dumps(tool['about'], ensure_ascii=False)))
    adapter = ('local read_only = ' + json.dumps(read_only) + '\nlocal sandbox = ' + json.dumps(sandbox)
               + '\nlocal create_only = ' + json.dumps(create_only)
               + '\nlocal replace_only = ' + json.dumps(replace_only)
               + '\nlocal network = ' + json.dumps(network)
               + '\nlocal outputs = ' + json.dumps(outputs) + '\nlocal tools = {'
               + ','.join(descriptions) + '}\n' + (native / 'setup.lua').read_text(encoding='utf-8'))
    label = 'OUTPUT' if outputs else 'SANDBOX' if sandbox else 'INSPECT' if read_only else 'AGENT'
    if create_only:
        label = 'CREATE'
    if replace_only:
        label = 'REPLACE'
    if network:
        label = 'WEB_' + label
    result = f'priv const {label}_PROMPT: str = {literal(adapter)}\n'
    if label == 'AGENT':
        question = json.dumps(schema['ask_user'], ensure_ascii=False, separators=(',', ':'))
        result += f'priv const INTERVIEW_TOOL: str = {literal(question)}\n'
    if label == 'SANDBOX':
        result += 'priv fn role_wire(name: str) -> Option<str> {\n'
        for name in groups['CREW_']:
            one = json.dumps(schema[name], ensure_ascii=False, separators=(',', ':'))
            result += f'    if name == "{name}" {{ return .Some({literal(one)}) }}\n'
        result += '    .None\n}\n'
    for mode, names in groups.items():
        wire = json.dumps([schema[name] for name in names], ensure_ascii=False, separators=(',', ':'))
        result += f'priv const {mode}{label}_SCHEMA: str = {literal(wire)}\n'
    return result


def review_template(name):
    source = (CORE / 'prompts' / (name + '.md')).read_text(encoding='utf-8')
    front, _, body = source.partition('\n---\n')
    if not front.startswith('---\n') or body.count('$@') != 1:
        raise ValueError(f'Expected {name}.md front matter and one task placeholder')
    return body.strip().split('$@')


def draft_constants():
    before, after = review_template('spec')
    opening, closing = review_template('intent')
    return (f'priv const SPEC_BEFORE: str = {literal(before)}\n'
            f'priv const SPEC_AFTER: str = {literal(after)}\n'
            f'priv const INTENT_BEFORE: str = {literal(opening)}\n'
            f'priv const INTENT_AFTER: str = {literal(closing)}\n')


def stage_crew(stage):
    roles = ('scout', 'planner', 'reviewer', 'judge', 'worker', 'checker')
    about = []
    lines = ['priv fn crew_role(name: str) -> Option<str> {']
    for role in roles:
        path = CORE / 'agents' / (role + '.md')
        if path.resolve(strict=True) != path or not path.is_file() or path.stat().st_size > 65536:
            raise ValueError(f'Invalid built-in role path {role}')
        header, sep, body = path.read_text(encoding='utf-8').partition('\n---\n')
        fields = dict(line.split(': ', 1) for line in header.splitlines()[1:] if ': ' in line)
        tools = set(x.strip() for x in fields.get('tools', '').split(',') if x)
        expected = set() if role in ('worker', 'checker') else {'ls', 'find', 'grep', 'read'}
        if (not sep or not header.startswith('---\n') or fields.get('name') != role or not body.strip()
                or tools != expected or fields.get('gets') != {'checker': 'requests', 'judge': 'goal'}.get(role)):
            raise ValueError(f'Unexpected role policy for {role}')
        about.append(f"{role}: {fields['description']}")
        lines.append(f'    if name == "{role}" {{ return .Some({literal(body.strip())}) }}')
    lines += ['    .None', '}']
    tool = dict(type='function', function=dict(
        name='subagent', description='Delegate one task alone and wait for its report. Same project and model, '
        'separate context. Only worker and checker can edit when the parent may edit. '
        'Provide all necessary details. ' + '\n'.join(about),
        parameters=dict(type='object', properties=dict(
            agent=dict(type='string', enum=roles),
            task=dict(type='string', description='Full task. {previous} inserts the last successful report.')),
            required=['agent', 'task'], additionalProperties=False)))
    encoded = json.dumps(tool, ensure_ascii=False, separators=(',', ':'))
    lines.append(f'priv const CREW_TOOL: str = {literal(encoded)}')
    # Keep text and enum values separate from the JSON framing. A role
    # description can contain quotes or the names of other schema fields.
    desc = tool['function']['description']
    pre, rest = encoded.split(json.dumps(desc, ensure_ascii=False), 1)
    names = json.dumps(roles, separators=(',', ':'))
    mid, tail = rest.split(names, 1)
    custom = desc.replace('Only worker and checker can edit when the parent may edit.',
                          'Each custom role inherits at most the allowed parent tools.')
    for key, value in [('START', pre), ('ABOUT', custom), ('NAMES', mid + names[:-1]), ('END', ']' + tail)]:
        lines.append(f'priv const ROLE_{key}: str = {literal(value)}')
    (stage / 'crew_roles.blood').write_text('\n'.join(lines) + '\n', encoding='utf-8')


def stage_templates(stage):
    # Only reviewed files are embedded. Never discover templates from the
    # build directory, the caller's profile or a checkout being worked on.
    prompts = ('plan', 'spec-review', 'check', 'implement', 'implement-and-review', 'scout-and-plan')
    skills = ('fix-bug', 'review-code')
    lines = ['priv fn template_builtin(name: str, skill: bool) -> Option<str> {']
    for group, names in (('true', skills), ('false', prompts)):
        for name in names:
            path = (CORE / 'skills' / name / 'SKILL.md' if group == 'true'
                    else CORE / 'prompts' / (name + '.md'))
            secure = path.resolve(strict=True)
            if secure != path or not path.is_file() or path.stat().st_size > 256 * 1024:
                raise ValueError(f'Invalid built-in command source {name}')
            source = path.read_text(encoding='utf-8')
            if not source.strip() or '\0' in source:
                raise ValueError(f'Invalid template text {name}')
            lines.append(f'    if skill == {group} && name == "{name}" {{ return .Some({literal(source)}) }}')
    lines += ['    .None', '}', '']
    (stage / 'template_sources.blood').write_text('\n'.join(lines), encoding='utf-8')


def stage_regex(root):
    # Source-only, local path dependency. Use only the reviewed package,
    # including the Unicode data used by the matcher, without fetching.
    src = CORE / "vendor" / "regex"
    digest = hashlib.sha256()
    files = sorted((path.relative_to(src).as_posix(), path) for path in src.rglob("*.blood"))
    for name, file in files:
        data = file.read_bytes().replace(b"\r\n", b"\n")
        digest.update(name.encode("ascii") + b"\0" + hashlib.sha256(data).digest())
        dest = root / "regex" / name
        dest.parent.mkdir(exist_ok=True, parents=True)
        dest.write_bytes(data)
    if digest.hexdigest() != "bb4435be85c389bf3fbbce220e769165796ec60b2598fc8f86d87f4b9acde083":
        raise ValueError("Unexpected sources for the vendored Blood regex package")
    (root / "workspace.blood").write_text(
        'Workspace { toolchain: "0.0.26", members: ["project", "regex"] }\n', encoding="ascii")


def lua_source(path):
    # Keep the source opaque, including interpolation and Lua long comments.
    source = path.read_text(encoding='utf-8')
    delimiter = '='
    while ']' + delimiter + ']' in source:
        delimiter += '='
    return f'[{delimiter}[\n{source}]{delimiter}]'


def ui_adapter():
    adapter = (CORE / 'native/ui_dispatch.lua').read_text(encoding='utf-8')
    host = (CORE / 'native/scene_host.lua').read_text(encoding='utf-8')
    radio = (ROOT / 'plugins/radio/vibe.lua').read_text(encoding='utf-8')
    files = {'core': CORE / 'src/core.lua'}
    for key in ('look', 'scenes', 'orbit', 'scene_city', 'scene_road', 'scene_nature', 'effects', 'motion', 'shows', 'crt', 'juice'):
        files[key] = CORE / 'lua' / (key + '.lua')
    sources = ',\n'.join(f'{key} = {lua_source(path)}' for key, path in files.items())
    # Only embed translated labels actually used by these built-in modules.
    words = json.loads((CORE / 'lang/ru.json').read_text(encoding='utf-8'))
    labels = set(re.findall(r'"([^"\\\n]+)"', sources))
    def literal(value):
        return json.dumps(value, ensure_ascii=False)
    translations = ',\n'.join(f'[{literal(k)}]={literal(words[k])}' for k in sorted(labels & words.keys()))
    sources += ',\nru = {' + translations + '}'
    # Only the built-in preloader is needed for LuaJIT FFI. A project's
    # ffi.lua or DLL must never be searched, even with a custom LUA_PATH.
    return ("package.path, package.cpath = '', ''\n"
            "for i = #package.loaders, 2, -1 do package.loaders[i] = nil end\n"
            f"return (function(...)\n{adapter}\nend)(..., function(...)\n{host}\nend, {{\n{sources}\n}}, "
            f"function(...)\n{radio}\nend)")


def stage_radio(stage):
    # Build the existing opt-in synthesizer into the project executable.
    # The standalone private chat has no UI module or audio symbols.
    cc, librarian = shutil.which('clang-cl.exe'), shutil.which('llvm-lib.exe')
    if not cc or not librarian:
        raise ValueError('Put clang-cl and llvm-lib from LLVM on PATH.')
    src = ROOT / 'plugins/radio'
    objects = []
    for name in ('engine', 'score', 'vibe'):
        obj = stage / 'lib' / (name + '.obj')
        fp = ['/fp:fast'] if name == 'engine' else []
        subprocess.run([cc, '/nologo', '/utf-8', '/std:c11', '/O2', '/MD', '/DZARYA_LINKED_RADIO',
                        *fp, '/c', src / (name + '.c'), '/Fo' + str(obj)], cwd=stage,
                       check=True, stdin=subprocess.DEVNULL)
        objects.append(obj)
    subprocess.run([librarian, '/out:' + str(stage / 'lib/zarya_radio.lib'), *objects],
                   check=True, cwd=stage, stdin=subprocess.DEVNULL)


def stage_plugins(stage):
    # Only the project client links the bounded Lua dispatcher. No external
    # profile is read during the build or embedded in the executable.
    cc, librarian = shutil.which('clang-cl.exe'), shutil.which('llvm-lib.exe')
    if not cc or not librarian:
        raise ValueError('Put clang-cl and llvm-lib from LLVM on PATH.')
    native = CORE / 'native'
    obj = stage / 'lib/plugin_vm.obj'
    subprocess.run([cc, '/nologo', '/utf-8', '/std:c11', '/O2', '/MD', '/c',
                    native / 'plugin_vm.c', '/Fo' + str(obj)], cwd=stage, check=True,
                   stdin=subprocess.DEVNULL)
    clip = stage / 'lib/clipboard_win.obj'
    subprocess.run([cc, '/nologo', '/utf-8', '/std:c11', '/O2', '/MD', '/W4', '/WX', '/c',
                    native / 'clipboard_win.c', '/Fo' + str(clip)], cwd=stage, check=True,
                   stdin=subprocess.DEVNULL)
    subprocess.run([librarian, '/out:' + str(stage / 'lib/zarya_plugins.lib'), obj, clip],
                   cwd=stage, check=True, stdin=subprocess.DEVNULL)
    dispatcher = (native / 'plugin.lua').read_text(encoding='utf-8')
    goal = (native / 'goal_host.lua').read_text(encoding='utf-8')
    marker = '-- EMBED_GOAL_MODULE'
    if goal.count(marker) != 1:
        raise ValueError('Missing or ambiguous embedded goal module')
    goal = goal.replace(marker, (CORE / 'lua/goal.lua').read_text(encoding='utf-8'))
    quick_host = (native / 'quick_host.lua').read_text(encoding='utf-8')
    quick_next = (CORE / 'lua/next.lua').read_text(encoding='utf-8')
    (stage / 'plugin_source.blood').write_text(
        f'priv const QUICK_HOST: str = {literal(quick_host)}\n'
        f'priv const QUICK_NEXT: str = {literal(quick_next)}\n'
        f'priv const PLUGIN_ADAPTER: str = {literal(dispatcher)}\n'
        f'priv const GOAL_ADAPTER: str = {literal(goal)}\n', encoding='utf-8')


def stage_language(stage):
    # Share the old client's reviewed dictionary without a runtime file
    # dependency. Only literal interface labels and help lines are eligible.
    words = json.loads((CORE / 'lang/ru.json').read_text(encoding='utf-8'))
    keys = set()
    for path in stage.glob('*.blood'):
        source = path.read_text(encoding='utf-8')
        keys.update(re.findall(r'ui_word\([\w.]+,\s*"([^"\\\n]+)"\)', source))
    keys.update(key for key in words if key.startswith(('/', 'Enter send ', 'During a task,')) and '\n' not in key)
    body = ['// SPDX-License-Identifier: Apache-2.0',
            'priv fn ui_word(language: UiLanguage, key: str) -> str {',
            '    if language == .English { return key.clone() }', '    match key {']
    for key in sorted(keys):
        value = words.get(key)
        if not isinstance(value, str) or not value or not all(c.isprintable() for c in key + value):
            raise ValueError(f'Missing or unsafe Russian interface label {key!r}')
        body.append(f'        {literal(key)} => {literal(value)},')
    body += ['        _ => key.clone(),', '    }', '}']
    (stage / 'language_words.blood').write_text('\n'.join(body) + '\n', encoding='utf-8')


def stage_sources(stage, library, agent=False, inspect=False):
    if inspect and (agent or library is not None):
        raise ValueError("The POSIX inspection target cannot link Windows tools.")
    (stage / 'lib').mkdir()
    if library is not None:
        shutil.copy2(library, stage / 'lib' / 'luajit.lib')
    elif agent:
        raise ValueError('The project build requires a Windows LuaJIT library.')
    inspection = "compact talk edit entries find head read search spec".split()
    for name in MODULES + (PROJECT + WINDOWS if agent else inspection if inspect else []):
        module = CORE / ('windows' if name in WINDOWS else 'blood') / (name + '.blood')
        # An exported C entry point may not be called from a function that
        # requires services. The native agent calls these modules directly.
        if (agent or inspect) and name not in WINDOWS and name != 'risk':
            src = re.sub(r'(?m)^@export\("zarya_\w+"\)\n', '', module.read_text(encoding='utf-8'))
            (stage / module.name).write_text(src, encoding='utf-8')
        else:
            shutil.copy2(module, stage)
    sources = ['standalone']
    if inspect:
        sources.append('posix')
    if agent:
        sources.append('native')
    for source in sources:
        for file in (CORE / source).glob('*.blood'):
            if inspect and source == 'standalone' and file.name in ('main.blood', 'package.blood'):
                continue
            if agent and source == 'standalone' and file.name in ('main.blood', 'package.blood', 'external.blood'):
                continue
            if (stage / file.name).exists():
                raise ValueError(f'Duplicate module {file.name}')
            if inspect and source == 'standalone' and file.name == 'console.blood':
                src = file.read_text(encoding='utf-8')
                old = 'reader.next_line() catch { _ => fail ChatInputError {} }'
                if src.count(old) != 1:
                    raise ValueError('Unexpected standalone input adapter')
                src = src.replace(old, 'posix_read_prompt(mut reader)?')
                src = src.replace('needs { std.sys.Stdio } fails { ChatInputError }',
                                  'needs { std.sys.Stdio, PosixEditor } fails { ChatInputError }')
                (stage / file.name).write_text(src, encoding='utf-8')
            else:
                shutil.copy2(file, stage)
    stage_language(stage)
    if inspect:
        adapter = (CORE / 'native/plugin.lua').read_text(encoding='utf-8')
        (stage / 'profile_adapter.blood').write_text(
            f'priv const PLUGIN_ADAPTER: str = {literal(adapter)}\n', encoding='utf-8')
        # Share the exact trusted-instruction framing with Windows while the
        # platform-specific loader remains descriptor-rooted on POSIX.
        guide = (CORE / 'native/guides.blood').read_text(encoding='utf-8')
        marker = 'priv fn guide_load('
        if guide.count(marker) != 1 or 'priv fn guide_append(' not in guide:
            raise ValueError('Unexpected trusted guide framing')
        (stage / 'guide_text.blood').write_text(guide.split(marker, 1)[0], encoding='utf-8')
        for name in 'plugin events message replay_rows path_parts inspect grep glob ignore_rules context_fold changes diff_text reader_cli reader_view intent_rules draft_review interview index_lower'.split():
            shutil.copy2(CORE / 'native' / (name + '.blood'), stage)
        # POSIX uses the same pure compaction and fold validation as Windows,
        # while keeping the platform-specific model and journal host separate.
        for source, marker, target in (
            ('compact_cmd.blood', 'priv fn compact_command(', 'compact_shared.blood'),
            ('transcript.blood', '// UI collection is opt-in', 'fold_replay.blood'),
        ):
            src = (CORE / 'native' / source).read_text(encoding='utf-8')
            if src.count(marker) != 1:
                raise ValueError(f'Unexpected shared compaction boundary: {source}')
            (stage / target).write_text(src.split(marker, 1)[0], encoding='utf-8')
        # Thread the editor only through the known prompt call chain. Fail
        # staging if a signature changes instead of silently missing a caller.
        editor_calls = {
            'conversation.blood': ('chat_control_console', 'converse', 'private_session'),
            'draft_review.blood': ('draft_review_input',),
            'intent_rules.blood': ('intent_decision',),
            'interview.blood': ('interview_ask',),
            'review.blood': ('posix_spec_decision',),
            'main.blood': ('inspect_turn',),
        }
        for filename, names in editor_calls.items():
            path = stage / filename
            src = path.read_text(encoding='utf-8')
            for name in names:
                pattern = rf'(\bfn\s+{name}\s*\([^{{]*?\bneeds\s*\{{)([^{{}}]*)(\}})'
                def editor_cap(match):
                    return match.group(1) + match.group(2).rstrip() + ', PosixEditor ' + match.group(3)
                src, count = re.subn(pattern, editor_cap, src, count=1)
                if count != 1:
                    raise ValueError(f'Unexpected POSIX prompt signature: {name}')
            path.write_text(src, encoding='utf-8')
    if agent:
        from blood_themes import stage_themes
        stage_themes(stage)
        stage_radio(stage)
        stage_plugins(stage)
        stage_templates(stage)
        stage_crew(stage)
        # No project path, external plugin search or user settings in this VM.
        adapter = ui_adapter()
        rhythm = (CORE / 'lua/rhythm.lua').read_text(encoding='utf-8')
        (stage / 'ui_sources.blood').write_text(
            f'priv const UI_DISPATCH: str = {literal(adapter)}\n'
            f'priv const UI_RHYTHM: str = {literal(rhythm)}\n', encoding='utf-8')
    if agent or inspect:
        for file in (ROOT / 'reader/blood').glob('reader_*.blood'):
            if (stage / file.name).exists():
                raise ValueError(f'Duplicate reader module {file.name}')
            shutil.copy2(file, stage)
    prompt = (CORE / 'lua/prompt.lua').read_text(encoding='utf-8')
    servers = (CORE / 'lua/servers.lua').read_text(encoding='utf-8') if agent else ''
    (stage / 'info.blood').write_text(
        f'priv const PROMPT_SOURCE: str = {literal(prompt)}\n'
        + (f'priv const SERVERS_SOURCE: str = {literal(servers)}\n'
           + agent_constants(True) + agent_constants(False) + agent_constants(False, True)
           + agent_constants(False, True, True)
           + agent_constants(False, network=True) + agent_constants(False, True, network=True)
           + agent_constants(False, True, True, network=True) + draft_constants()
           if agent else agent_constants(True) + agent_constants(False, create_only=True)
           + agent_constants(False, replace_only=True) if inspect else ''), encoding='utf-8')


def check_imports(exe):
    # A Windows import library also ends in .lib. Do not install a client
    # that will silently look for a Lua, Blood or Zarya DLL on the user PATH.
    inspect = shutil.which('llvm-readobj')
    if not inspect:
        raise ValueError('Put llvm-readobj from the LLVM toolchain on PATH')
    output = subprocess.check_output([inspect, '--coff-imports', exe])
    names = [line.strip().split(b': ', 1)[1].lower() for line in output.splitlines()
             if line.strip().startswith(b'Name: ')]
    if b'kernel32.dll' not in names or any(n.startswith((b'lua', b'zarya', b'blood', b'std-', b'vibe')) for n in names):
        raise ValueError(f'Expected a standalone executable, got {names!r}')


def adapt_scheduler(stage, compiler, env):
    # The pinned SDK predates the stdlib's Tasks.Live rename. Probe the stdlib
    # paired with the compiler because development builds share release versions.
    probe = stage.parent / 'scheduler_probe'
    probe.mkdir()
    (probe / 'package.blood').write_text(
        'Package { name: "scheduler_probe", entry: "main", caps: [.Scheduler] }\n', encoding='ascii')
    (probe / 'main.blood').write_text(
        'pub fn main() -> u8 { provide { std.tasks.Tasks.Live } { 0 } }\n', encoding='ascii')
    probe_env = {**env, 'BLOOD_DB': str(stage.parent / 'scheduler_probe_db')}
    result = subprocess.run([compiler, 'check', '--offline'], cwd=probe, env=probe_env,
                            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    if result.returncode == 0:
        return
    if b'unbound_name' not in result.stdout or b'unknown layer `std.tasks.Tasks.Live`' not in result.stdout:
        raise ValueError(f'Cannot check the Blood scheduler API:\n{result.stdout.decode(errors="replace")}')
    main = stage / 'main.blood'
    src = main.read_text(encoding='utf-8')
    if src.count('std.tasks.Tasks.Live') != 1:
        raise ValueError('Unexpected Windows scheduler provider')
    main.write_text(src.replace('std.tasks.Tasks.Live', 'std.tasks.PoolTasks'), encoding='utf-8')


def build(args):
    compiler = args.compiler.resolve(strict=True)
    library = args.luajit.resolve(strict=True)
    prefix = args.prefix.resolve()
    if prefix.exists() or os.name != 'nt':
        raise ValueError('Use a new prefix and a Windows x64 compiler')
    with tempfile.TemporaryDirectory(prefix='zarya-chat-') as tmp:
        stage = Path(tmp)
        if args.agent:
            stage_regex(stage)
            stage = stage / "project"
            stage.mkdir()
        stage_sources(stage, library, args.agent)
        env = {**os.environ, 'BLOOD_TOOLCHAIN': 'local'}
        if args.agent:
            adapt_scheduler(stage, compiler, env)
        exe = stage / ('zarya.exe' if args.agent else 'zarya-chat.exe')
        mode = '--dev' if args.dev else '--release'
        def blood(*options):
            subprocess.run([compiler, *options, '--offline'], cwd=stage, env=env,
                           check=True, stdin=subprocess.DEVNULL)
        if args.test:
            blood('test', mode)
        blood('build', 'main', mode, '--lto', 'off', '-o', exe)
        check_imports(exe)
        prefix.mkdir(parents=True)
        shutil.copy2(exe, prefix)
    for name in ('LICENSE', 'THIRD_PARTY.md', 'SECURITY.md'):
        shutil.copy2(ROOT / name, prefix)
    shutil.copytree(ROOT / 'LICENSES', prefix / 'LICENSES')
    if args.agent:
        (prefix / 'native-blood.txt').write_bytes(b'zarya-blood-v1\n')
    print('Installed', prefix / exe.name, flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--compiler', type=Path, required=True)
    parser.add_argument('--luajit', type=Path, required=True, help='Static LuaJIT library built for Windows x64')
    parser.add_argument('--prefix', type=Path)
    parser.add_argument('--agent', action='store_true', help='Enable project file tools for non-private -p tasks')
    parser.add_argument('--dev', action='store_true')
    parser.add_argument('--test', action='store_true')
    try:
        args = parser.parse_args()
        if args.prefix is None:
            args.prefix = ROOT / ('out/native' if args.agent else 'out/chat')
        build(args)
    except (OSError, ValueError, subprocess.SubprocessError) as err:
        sys.exit(str(err))
