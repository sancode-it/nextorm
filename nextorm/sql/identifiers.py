"""Quoting of table, column and alias names."""

from __future__ import annotations

import re

__all__ = ["RESERVED_WORDS", "quote_identifier"]

#: Words that SQLite, PostgreSQL or MariaDB cannot use as an unquoted table or
#: column name, or silently read as something else (``SELECT user``).
RESERVED_WORDS = frozenset(
    """
    accessible add all alter analyse analyze and any array as asc asensitive asymmetric
    authorization autoincrement before between bigint binary blob both by call cascade case
    cast change char character check collate collation column commit concurrently condition
    constraint continue convert create cross current_catalog current_date current_role
    current_schema current_time current_timestamp current_user cursor databases day_hour
    day_microsecond day_minute day_second dec decimal declare default deferrable delayed
    delete delete_domain_id desc describe deterministic distinct distinctrow div do
    do_domain_ids double drop dual each else elseif enclosed end escape escaped except
    exists exit explain false fetch float float4 float8 for force foreign freeze from full
    fulltext grant group having high_priority hour_microsecond hour_minute hour_second if
    ignore ignore_domain_ids ilike in index infile initially inner inout insensitive insert
    int int1 int2 int3 int4 int8 integer intersect interval into is isnull iterate join key
    keys kill lateral leading leave left like limit linear lines load localtime
    localtimestamp lock long longblob longtext loop low_priority master_demote_to_replica
    master_demote_to_slave master_ssl_verify_server_cert match maxvalue mediumblob mediumint
    mediumtext middleint minute_microsecond minute_second mod modifies natural
    no_write_to_binlog not nothing notnull null numeric offset on only optimize optionally
    or order out outer outfile over overlaps page_checksum parse_vcol_expr partition placing
    portion precision primary procedure purge raise range read read_write reads real
    recursive ref_system_id references regexp release rename repeat replace require resignal
    restrict return returning revoke right rlike row_number rows schemas second_microsecond
    select sensitive separator session_user set show signal similar smallint some spatial
    specific sql sql_big_result sql_buffer_result sql_cache sql_calc_found_rows sql_no_cache
    sql_small_result sqlexception sqlstate sqlwarning ssl starting stats_auto_recalc
    stats_persistent stats_sample_pages straight_join symmetric system_user table
    tablesample terminated then tinyblob tinyint tinytext to trailing transaction trigger
    true undo union unique unlock unsigned update usage use user using utc_date utc_time
    utc_timestamp value values varbinary varchar varcharacter variadic varying verbose when
    where while window with write xor year_month zerofill
    """.split()  # noqa: SIM905 -- far more readable than a list of strings
)

_PLAIN = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


def quote_identifier(name: str, quote: str = '"') -> str:
    """Return *name* wrapped in *quote* if the database would not read it as is.

    Reserved words are quoted, and names with capitals, which the schema DDL
    creates case-sensitively.  Anything that is not a plain name, such as ``*``
    or an expression, is returned unchanged.
    """
    if not _PLAIN.fullmatch(name):
        return name
    if name.lower() in RESERVED_WORDS or name != name.lower():
        return f"{quote}{name}{quote}"
    return name
