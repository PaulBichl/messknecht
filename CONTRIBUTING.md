# Contributing

## Setup

```bash
# Create development environment
hatch env create

# Install pre-commit hooks
hatch run fix install
```

## Development

```bash
# Type checking
hatch run type

# Code style check & fix
hatch run style
hatch run fix

# Run tests
hatch run test

# Test with coverage
hatch run test --cov=src
```

## Code Style

- Use type hints for all functions
- Write docstrings for public functions
- Use descriptive variable names
- Keep functions small and focused

Example:
```python
from __future__ import annotations

def process_data(items: list[str]) -> dict[str, int]:
    """Process items and return count by length."""
    return {item: len(item) for item in items}
```

## Testing

- CI (`.github/workflows/ci.yml`) runs lint, type check and the unit tests with
  coverage on every push to `master` and every pull request. The coverage report
  is shown in the job summary and uploaded to
  [Codecov](https://codecov.io/gh/PaulBichl/messknecht). The lab tests skip in
  CI, so the coverage number reflects only the unit tests. Lab coverage is
  uploaded from the bench under separate flags. See "Testing" in the
  [developer guide](./docs/developer-guide.md#testing).
- After a lab session, commit the updated `lab-results/` folder.
- Place unit tests in `tests/unit/`
- Use descriptive test names: `test_function_name_case`
- Add tests for new features

## Before Committing

```bash
hatch run type
hatch run style
hatch run fix --all-files
hatch run test
```

---

Thanks for contributing!
