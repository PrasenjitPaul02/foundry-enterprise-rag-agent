import json
import logging
import os
import re
from enum import StrEnum

import pyodbc
from dotenv import load_dotenv
from fastmcp import FastMCP

load_dotenv()

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
logger = logging.getLogger(__name__)

MAX_ROWS = 100
ALLOWED_TABLES = {"products", "customers", "orders"}

_BLOCKED_KEYWORDS = (
    "INSERT", "UPDATE", "DELETE", "DROP", "TRUNCATE", "ALTER", "CREATE", "MERGE",
    "EXEC", "EXECUTE", "INTO", "WITH", "DECLARE", "GRANT", "REVOKE", "DENY",
    "UNION", "WAITFOR", "SHUTDOWN", "DBCC", "BACKUP", "RESTORE", "BULK",
    "OPENROWSET", "OPENDATASOURCE", "INFORMATION_SCHEMA",
)
_BLOCKED_PATTERNS = [
    *(rf"\b{kw}\b" for kw in _BLOCKED_KEYWORDS),
    r"\bxp_\w+", r"\bsp_\w+", r"\bsys\.", r"--", r"/\*", r"\*/",
]

_CLAUSE_END = (
    r"(?=\bWHERE\b|\bGROUP\b|\bORDER\b|\bHAVING\b|\bJOIN\b|\bINNER\b"
    r"|\bLEFT\b|\bRIGHT\b|\bFULL\b|\bCROSS\b|\bOFFSET\b|\bFETCH\b|$)"
)
_FROM_CLAUSE_RE = re.compile(rf"\bFROM\s+(.*?){_CLAUSE_END}", re.IGNORECASE | re.DOTALL)
_JOIN_TARGET_RE = re.compile(r"\bJOIN\s+([^\s,(]+)", re.IGNORECASE)
_TOP_PREFIX_RE = re.compile(
    r"^\s*SELECT\s+(DISTINCT\s+)?(?:TOP\s*\(?\s*(\d+)\s*\)?\s+)?",
    re.IGNORECASE,
)
_TOP_NON_NUMERIC_RE = re.compile(
    r"^\s*SELECT\s+(?:DISTINCT\s+)?TOP\b(?!\s*\(?\s*\d+\s*\)?\s)",
    re.IGNORECASE,
)


class TableName(StrEnum):
    products = "products"
    customers = "customers"
    orders = "orders"


def get_connection() -> pyodbc.Connection:
    required = {
        "AZURE_SQL_SERVER": os.getenv("AZURE_SQL_SERVER", ""),
        "AZURE_SQL_DATABASE": os.getenv("AZURE_SQL_DATABASE", ""),
        "AZURE_SQL_USER": os.getenv("AZURE_SQL_USER", ""),
        "AZURE_SQL_PASSWORD": os.getenv("AZURE_SQL_PASSWORD", ""),
    }
    missing = [name for name, val in required.items() if not val]
    if missing:
        raise ValueError(f"Missing required Azure SQL env vars: {', '.join(missing)}")

    driver = os.getenv("AZURE_SQL_DRIVER", "{ODBC Driver 18 for SQL Server}")
    conn_str = (
        f"DRIVER={driver};"
        f"SERVER={required['AZURE_SQL_SERVER']};"
        f"DATABASE={required['AZURE_SQL_DATABASE']};"
        f"UID={required['AZURE_SQL_USER']};"
        f"PWD={required['AZURE_SQL_PASSWORD']};"
        "Encrypt=yes;TrustServerCertificate=no;Connection Timeout=30;"
    )
    return pyodbc.connect(conn_str)


def validate_sql(query: str) -> tuple[bool, str]:
    stripped = query.strip()
    if not stripped:
        return False, "Query must not be empty."

    without_trailing = stripped.removesuffix(";").rstrip()
    if ";" in without_trailing:
        return False, "Multiple SQL statements are not allowed."

    if not re.match(r"^SELECT\b", without_trailing, re.IGNORECASE):
        return False, "Only SELECT queries are allowed."

    for pattern in _BLOCKED_PATTERNS:
        if re.search(pattern, without_trailing, re.IGNORECASE):
            return False, f"Query contains blocked pattern: {pattern}"

    if _TOP_NON_NUMERIC_RE.match(without_trailing):
        return False, "TOP clause must use a numeric literal."

    return True, ""


def _validate_identifier(raw_target: str) -> tuple[bool, str]:
    cleaned = raw_target.strip().split()[0].replace("[", "").replace("]", "")
    if not cleaned or cleaned.startswith("("):
        return False, "Subqueries and invalid table expressions are not allowed."

    parts = cleaned.split(".")
    if len(parts) == 2:
        schema, table = parts
        if schema.lower() != "dbo":
            return False, f"Schema '{schema}' is not allowed; only 'dbo' is permitted."
    elif len(parts) == 1:
        table = parts[0]
    else:
        return False, f"Invalid table reference: '{raw_target}'."

    if table.lower() not in ALLOWED_TABLES:
        return False, f"Table '{table}' is not allowed. Allowed: {sorted(ALLOWED_TABLES)}"
    return True, ""


def validate_table_access(query: str) -> tuple[bool, str]:
    targets: list[str] = []
    for from_clause in _FROM_CLAUSE_RE.findall(query):
        if "(" in from_clause:
            return False, "Subqueries in FROM clause are not allowed."
        targets.extend(item for item in from_clause.split(",") if item.strip())

    targets.extend(_JOIN_TARGET_RE.findall(query))
    if not targets:
        return False, "Query must reference at least one allowed table."

    for target in targets:
        ok, error = _validate_identifier(target)
        if not ok:
            return False, error
    return True, ""


def enforce_row_limit(query: str) -> str:
    stripped = query.strip().rstrip(";")
    match = _TOP_PREFIX_RE.match(stripped)
    if not match:
        raise ValueError("Query must begin with SELECT.")
    distinct = match.group(1) or ""
    raw_top = match.group(2)
    limit = min(int(raw_top), MAX_ROWS) if raw_top is not None else MAX_ROWS
    return f"SELECT {distinct}TOP {limit} {stripped[match.end():].lstrip()}"


def _execute_select(sql: str, params: list[str] | None = None) -> tuple[list[str], list[dict]]:
    conn = get_connection()
    try:
        cursor = conn.cursor()
        cursor.execute(sql, params) if params else cursor.execute(sql)
        columns = [desc[0] for desc in cursor.description]
        rows = cursor.fetchall()
        return columns, [dict(zip(columns, [str(v) for v in row], strict=True)) for row in rows]
    finally:
        conn.close()


mcp = FastMCP(
    "Azure SQL MCP Server",
    instructions="Read-only SELECT access to products, customers, and orders (max 100 rows).",
)


@mcp.tool()
def query_database(query: str) -> str:
    """Execute a read-only SELECT query (max 100 rows).

    Allowed tables: products (id, name, category, price, stock_quantity),
    customers (id, name, email, city, join_date),
    orders (id, customer_id, product_id, quantity, total_amount, order_date, status).
    """
    is_safe, error = validate_sql(query)
    if not is_safe:
        return f"Query blocked: {error}"

    is_allowed, error = validate_table_access(query)
    if not is_allowed:
        return f"Access denied: {error}"

    bounded_query = enforce_row_limit(query)
    logger.info("Executing query_database: %s", bounded_query)

    try:
        columns, results = _execute_select(bounded_query)
        return json.dumps({"row_count": len(results), "columns": columns, "data": results})
    except pyodbc.Error:
        logger.exception("Azure SQL query_database failed")
        return "Database query failed."


@mcp.tool()
def get_schema(table_name: TableName) -> str:
    """Return column names, types, nullability, and defaults for an allowed table."""
    logger.info("Executing get_schema for table=%s", table_name.value)
    query = """
        SELECT COLUMN_NAME, DATA_TYPE, IS_NULLABLE, CHARACTER_MAXIMUM_LENGTH, COLUMN_DEFAULT
        FROM INFORMATION_SCHEMA.COLUMNS
        WHERE TABLE_NAME = ? AND TABLE_SCHEMA = 'dbo'
        ORDER BY ORDINAL_POSITION
    """

    try:
        _, schema_info = _execute_select(query, [table_name.value])
        return json.dumps({"table": table_name.value, "columns": schema_info})
    except pyodbc.Error:
        logger.exception("Azure SQL get_schema failed for table=%s", table_name.value)
        return "Database schema lookup failed."


if __name__ == "__main__":
    mcp.run(
        transport="streamable-http",
        host=os.getenv("MCP_HOST", "0.0.0.0"),
        port=int(os.getenv("MCP_PORT", "8001")),
    )
