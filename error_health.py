"""
Structured error logging and agent heartbeat tracking.

Makes silent failures visible by recording every caught exception
to the error_log table and tracking per-agent liveness via heartbeat.
"""

from database import _pool_conn


def record_error(module: str, function_name: str, error: str,
                 severity: str = "error") -> None:
    """Write a structured error row to the error_log table.

    Call this inside every except block that currently only prints.
    The existing print statement stays — this adds structured storage.
    """
    try:
        with _pool_conn(commit=True) as (conn, cur):
            cur.execute("""
                INSERT INTO error_log (module, function_name, error_type,
                                       error_message, severity)
                VALUES (%s, %s, %s, %s, %s)
            """, (module, function_name, type(error).__name__,
                  str(error)[:2000], severity))
    except Exception:
        pass


def record_heartbeat(agent_name: str) -> None:
    """Record that an agent is alive and functioning.

    Call this at the END of each agent's evolve() or main method,
    AFTER the work completes successfully. A missing heartbeat
    means the agent errored or stalled.
    """
    try:
        with _pool_conn(commit=True) as (conn, cur):
            cur.execute("""
                INSERT INTO heartbeat (agent_name, last_seen)
                VALUES (%s, NOW())
                ON CONFLICT (agent_name)
                DO UPDATE SET last_seen = NOW()
            """, (agent_name,))
    except Exception:
        pass


def get_stale_agents(threshold_minutes: int = 60) -> list:
    """Return agents whose heartbeat is older than threshold_minutes."""
    try:
        with _pool_conn() as (conn, cur):
            cur.execute("""
                SELECT agent_name, last_seen,
                       EXTRACT(EPOCH FROM (NOW() - last_seen)) / 60 AS minutes_ago
                FROM heartbeat
                WHERE last_seen < NOW() - make_interval(mins => %s)
                ORDER BY last_seen ASC
            """, (threshold_minutes,))
            rows = cur.fetchall()
            return [
                {"agent_name": r[0], "last_seen": str(r[1]),
                 "minutes_ago": round(r[2], 1)}
                for r in rows
            ]
    except Exception:
        return []


def get_heartbeat_status() -> list:
    """Return all agents and their last heartbeat time, newest first."""
    try:
        with _pool_conn() as (conn, cur):
            cur.execute("""
                SELECT agent_name, last_seen,
                       EXTRACT(EPOCH FROM (NOW() - last_seen)) / 60 AS minutes_ago
                FROM heartbeat
                ORDER BY last_seen DESC
            """)
            rows = cur.fetchall()
            return [
                {"agent_name": r[0], "last_seen": str(r[1]),
                 "minutes_ago": round(r[2], 1),
                 "status": "healthy" if r[2] < 30 else
                           "warning" if r[2] < 60 else "stale"}
                for r in rows
            ]
    except Exception:
        return []


def get_recent_errors(limit: int = 50) -> list:
    """Return the most recent structured errors, newest first."""
    try:
        with _pool_conn() as (conn, cur):
            cur.execute("""
                SELECT module, function_name, error_type,
                       error_message, severity, created_at
                FROM error_log
                ORDER BY created_at DESC
                LIMIT %s
            """, (limit,))
            rows = cur.fetchall()
            return [
                {"module": r[0], "function": r[1], "error_type": r[2],
                 "message": r[3], "severity": r[4], "time": str(r[5])}
                for r in rows
            ]
    except Exception:
        return []
