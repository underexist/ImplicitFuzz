# ImplicitFuzz

**Intelligent Fuzzing Based on Implicit Dependencies of Kernel Objects**

A research implementation for fuzzing testing that identifies and exploits implicit dependencies between kernel objects to improve test coverage and bug discovery.

## Overview

ImplicitFuzz is a research project focused on intelligent fuzzing techniques that leverage implicit dependencies between kernel objects. Traditional fuzzing approaches may miss critical bugs that only manifest when specific object dependency relationships are present. This tool aims to identify and test these hidden dependency chains.

## Multi-agent handoff experiment (CSCWD 2027)

`ifz` runs a three-agent pipeline (Constraint Extractor -> Seed Generator <-> Verifier) on syzkaller
programs in QEMU VMs and compares **free-text** vs **structured** handoffs under identical budgets, with
upstream syzkaller SeedGen (`syz-aflow -workflow seed-gen-file-line`) as an external baseline.
Validity is judged by an arm-independent oracle: KCOV target-line coverage + a bpftrace state probe.

```
ifz dry-run                       # offline smoke test
ifz check-env -c configs/experiment.yaml
ifz run -c configs/experiment.yaml --hours 24
ifz seedgen prepare|run|collect -c configs/experiment.yaml
ifz reverify -c configs/experiment.yaml
ifz analyze -c configs/experiment.yaml --audit
ifz repair select|freeze|run -c configs/experiment.yaml   # reviewed plan and paired retries; see docs/OFFLINE_EVIDENCE.md
ifz analyze -c configs/experiment.yaml --audit-score runs/<exp>/analysis/audit_sample.csv
```
Experiment design and runbook (Chinese): [docs/EXPERIMENT.md](docs/EXPERIMENT.md);
paper plan: [docs/PAPER_PLAN.md](docs/PAPER_PLAN.md); pre-registration: [targets/PREREGISTRATION.md](targets/PREREGISTRATION.md).

## Features

- Automatic detection of implicit kernel object dependencies
- Intelligent test case generation based on dependency graphs
- Coverage-guided fuzzing with dependency awareness
- Comprehensive reporting and analysis tools

## Project Structure

```
ImplicitFuzz/
├── src/
│   └── implicitfuzz/       # Main package source code
├── tests/                  # Unit and integration tests
├── docs/                   # Documentation
├── scripts/                # Utility scripts
├── data/                   # Data files and results
├── requirements.txt        # Project dependencies
└── setup.py               # Package configuration
```

## Installation

### 1. Clone the repository

```bash
cd /Users/junyuxu/Projects/ImplicitFuzz
```

### 2. Create and activate virtual environment

```bash
python3 -m venv venv
source venv/bin/activate  # On macOS/Linux
```

### 3. Install dependencies

```bash
pip install -r requirements.txt
```

### 4. Install package in development mode

```bash
pip install -e .
```

## Quick Start

```python
from implicitfuzz import __version__

print(f"ImplicitFuzz version: {__version__}")
```

## Development

### Running Tests

```bash
pytest
```

### Code Formatting

```bash
black src/ tests/
```

### Type Checking

```bash
mypy src/
```

## Research Background

This project implements the research on "Intelligent Fuzzing Based on Implicit Dependencies of Kernel Objects" (基于内核对象隐性依赖的智能化模糊测试研究).

## License

This is a research project. Please contact the author for licensing information.

## Author

Junyu Xu

## Contributing

This is a research project. If you're interested in contributing, please reach out to discuss potential collaboration.
