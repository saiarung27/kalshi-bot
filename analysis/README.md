# Apple Security Research Pipeline

Automated vulnerability research pipeline targeting WebKit/JavaScriptCore for Apple Security Bounty.

## Quick Start

### Phase 1: Environment Setup

```bash
# 1. Clone WebKit (sparse checkout, ~500MB)
python3 scripts/setup_webkit.py

# 2. Build ASAN-enabled jsc (takes 30-60 min on first run)
./scripts/build_jsc_asan.sh

# 3. Verify build
echo 'print("Working");' | $(cat ~/webkit-src/.jsc_path) -
```

### Environment Variables

Add to `.env` file in repo root:

```bash
# Required for AI analysis phases
ANTHROPIC_API_KEY=sk-ant-...
OPENAI_API_KEY=sk-...

# Optional: override default paths
WEBKIT_SRC=~/webkit-src
JSC_PATH=~/webkit-src/WebKitBuild/Debug/bin/jsc
```

## Project Structure

```
/
├── scripts/           # Setup and build automation
│   ├── setup_webkit.py
│   └── build_jsc_asan.sh
├── analysis/          # Static analysis and AI triage
│   ├── extract_snippets.py
│   └── ai_triage.py
├── harness/           # Test execution and crash detection
│   ├── run_js_case.py
│   └── batch_run.py
├── fuzzing/           # Testcase generation
│   └── generate_cases.py
├── crash_triage/      # Crash dedup and minimization
│   ├── dedupe_crashes.py
│   └── minimize_case.py
├── corpus/            # Test inputs
│   ├── seed/          # Manual seeds
│   └── generated/     # AI-generated cases
├── reports/           # Bounty report templates
│   └── templates/
└── docs/              # Documentation
```

## Phases

- **Phase 1** (Current): Environment & Target Setup
- **Phase 2**: Corpus & Harness for JS Testcases
- **Phase 3**: AI-Guided Static Triage
- **Phase 4**: AI-Guided Fuzzing Input Generation
- **Phase 5**: Crash Dedup, Classification, Minimization
- **Phase 6**: Apple Bounty Report Prep

## Targets

| Component | Priority | Bug Types |
|-----------|----------|-----------|
| JavaScriptCore JIT | High | UAF, OOB, type confusion |
| JavaScriptCore GC | High | UAF, double-free |
| JavaScriptCore Parser | Medium | Logic bugs, OOB |
| WebCore DOM | Medium | UAF, OOB, type confusion |

## Apple Bounty Categories

- WebContent RCE: Execution in Safari sandbox
- WebKit sandbox escape: Breaking out of WebContent sandbox
- Privilege escalation: Gaining higher privileges

## References

- [Apple Security Bounty](https://security.apple.com/bounty/guidelines)
- [WebKit Source](https://github.com/WebKit/WebKit)
- [WebKit Build Docs](https://trac.webkit.org/wiki/BuildingWebKit)
