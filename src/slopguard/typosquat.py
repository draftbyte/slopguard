"""Levenshtein-based typosquat heuristics against a small popular-package list.

Honesty note: the built-in list covers only the ~100 most popular PyPI
packages. A typosquat verdict against this list is a *hint*, not a security
determination; anything outside the list is simply not checked.
"""

from __future__ import annotations

# ~100 popular PyPI packages (top by downloads as of late 2026, approximate
# and intentionally conservative). Coverage is documented in the README.
POPULAR_PACKAGES = frozenset([
    "requests", "urllib3", "pip", "setuptools", "wheel", "certifi", "idna",
    "charset-normalizer", "click", "pyyaml", "numpy", "pandas", "scipy",
    "matplotlib", "seaborn", "scikit-learn", "joblib", "threadpoolctl",
    "tensorflow", "keras", "torch", "torchvision", "transformers",
    "huggingface-hub", "tokenizers", "safetensors", "accelerate", "datasets",
    "evaluate", "openai", "anthropic", "google-generativeai", "boto3",
    "botocore", "s3transfer", "awscli", "azure-core", "azure-identity",
    "google-api-core", "google-auth", "google-cloud-storage", "flask",
    "flask-cors", "flask-sqlalchemy", "werkzeug", "jinja2", "markupsafe",
    "django", "djangorestframework", "fastapi", "starlette", "pydantic",
    "pydantic-core", "uvicorn", "gunicorn", "httpx", "aiohttp", "aiofiles",
    "sqlalchemy", "alembic", "alembic", "psycopg2-binary", "pymysql", "redis",
    "celery", "kombu", "amqp", "rabbitmq", "pytest", "pytest-cov", "mock",
    "coverage", "tox", "black", "ruff", "mypy", "flake8", "isort", "pylint",
    "bandit", "pre-commit", "beautifulsoup4", "soupsieve", "lxml", "selenium",
    "scrapy", "twisted", "tqdm", "rich", "colorama", "termcolor", "loguru",
    "structlog", "python-dateutil", "pytz", "tzdata", "six", "packaging",
    "typing-extensions", "annotated-types", "anyio", "sniffio", "attrs",
    "cryptography", "cffi", "pycparser", "pyopenssl", "pillow", "opencv-python",
    "imageio", "networkx", "sympy", "openpyxl", "xlsxwriter", "python-dotenv",
    "pydantic-settings", "pytest-asyncio", "regex", "cloudpickle", "cython",
])


def levenshtein(a: str, b: str) -> int:
    """Classic edit distance (insert/delete/substitute), O(len*len) DP."""
    if a == b:
        return 0
    if len(a) < len(b):
        a, b = b, a
    previous = list(range(len(b) + 1))
    for i, ca in enumerate(a, start=1):
        current = [i]
        for j, cb in enumerate(b, start=1):
            cost = 0 if ca == cb else 1
            current.append(min(
                previous[j] + 1,        # deletion
                current[j - 1] + 1,     # insertion
                previous[j - 1] + cost, # substitution
            ))
        previous = current
    return previous[-1]


def normalize(name: str) -> str:
    """PEP 503 normalisation: lowercase, collapse -/_/. runs to '-'."""
    import re
    return re.sub(r"[-_.]+", "-", name).lower()


def find_typosquat(name: str, max_distance: int = 2, known=None):
    """Return (popular_name, distance) if name is 1..max_distance away from a
    popular package, else None.

    Distance 0 means an exact match with the popular list (not a typo). Only
    distances 1..max_distance count as typosquat suspects.
    """
    norm = normalize(name)
    pool = known if known is not None else POPULAR_PACKAGES
    best = None
    for candidate in sorted(pool):
        cnorm = normalize(candidate)
        d = levenshtein(norm, cnorm)
        if d == 0:
            return None  # exact popular match: not a suspect
        if 1 <= d <= max_distance and (best is None or d < best[1]):
            best = (candidate, d)
    return best
