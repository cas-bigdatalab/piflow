---
name: mysql_source_stop
description: MySQL table source operator.
name_zh: MySQL table source operator
node_type: source
input_params:
  - name: source_id
    name_zh: source id
    role: data
    type: string
    required: true
    description: MySQL source id.
  - name: table_name
    name_zh: table name
    role: data
    type: string
    required: true
    description: Table name in the registered database.
  - name: output
    name_zh: output path
    role: output_data
    type: string
    required: true
    description: Local CSV output path.
output_params:
  - name: output
    name_zh: output
    role: output_data
    type: string
    description: Local CSV file reference.
tag: input
publisher: COMMUNITY
---

# mysql_source_stop

Reads a table from a registered MySQL source and exports it as a UTF-8 CSV file.

## Usage

```bash
python scripts/run_mysql_source_stop.py \
  --source_id <source_id> \
  --table_name <table_name> \
  --output <output>
```

The source ID identifies a MySQL connection with a fixed database. The table name must be a single validated table identifier; do not pass `database.table` or SQL expressions.
