import streamlit as st
import pandas as pd
import json
from datetime import date

# --- Utility Functions ---
def to_snake_case(name):
    return name.strip().replace(" ", "_").replace("-", "_").lower()

def clean_and_select(df):
    expected_cols = {
        'source table': 'source_table',
        'source column': 'source_column',
        'datatype': 'datatype',
        'target schema': 'target_schema',
        'target table': 'target_table',
        'target column': 'target_column',
        'target datatype': 'target_datatype',
        'column description': 'column_description'
    }

    renamed_cols = {}
    for col in df.columns:
        col_lower = col.strip().lower()
        if col_lower in expected_cols:
            renamed_cols[col] = expected_cols[col_lower]

    if not renamed_cols:
        raise ValueError(f"Could not find any expected columns. Raw columns: {list(df.columns)}")

    df = df.rename(columns=renamed_cols)
    df = df[list(renamed_cols.values())]
    df = df.fillna("")
    return df

def extract_metadata_and_data(file, filetype):
    metadata = {}
    df = None

    if filetype == "csv":
        all_lines = file.read().decode('utf-8').splitlines()
        metadata_lines = all_lines[:7]
        data_lines = all_lines[7:]

        for line in metadata_lines:
            if ',' in line:
                key, val = line.split(',', 1)
                metadata[to_snake_case(key.strip())] = val.strip()

        from io import StringIO
        df = pd.read_csv(StringIO('\n'.join(data_lines)))

    elif filetype == "xlsx":
        xls = pd.ExcelFile(file)
        sheet = xls.sheet_names[0]

        temp_df = pd.read_excel(xls, sheet_name=sheet, header=None)

        # Extract metadata from first 7 rows
        for i in range(7):
            if pd.notna(temp_df.iloc[i, 0]):
                key = to_snake_case(str(temp_df.iloc[i, 0]))
                val = str(temp_df.iloc[i, 1]) if pd.notna(temp_df.iloc[i, 1]) else ""
                metadata[key] = val

        expected_headers = ['Source Table', 'Source column', 'Datatype', 'Target Schema', 'Target Table',
                            'Target column', 'Target Datatype', 'column description']

        header_row = None
        for i in range(7, min(20, len(temp_df))):
            row_values = temp_df.iloc[i].astype(str).str.strip().str.lower().tolist()
            # Check if all expected headers are somewhere in this row (case-insensitive)
            if all(any(expected.lower() in val for val in row_values) for expected in expected_headers):
                header_row = i
                break

        if header_row is None:
            raise ValueError("Could not find the header row in the Excel file.")

        df = pd.read_excel(file, sheet_name=sheet, header=header_row)

    return metadata, df

def generate_stage_json(df, pk_list, stage_table_name, source_name):
    columns = [{"column_name": to_snake_case(row['source_column']), "data_type": "string"} for _, row in df.iterrows()]
    return json.dumps({
        "source_name": source_name,
        "schema_name": "stage",
        "table_name": stage_table_name,
        "columns": columns,
        "primary_keys": pk_list,
        "foreign_keys": [],
        "serial_columns": []
    }, indent=4)

def generate_prod_json(df, pk_list, prod_table_name, table_desc):
    columns = [{
        "column_name": to_snake_case(row['target_column']),
        "data_type": row['target_datatype'].lower(),
        "column_description": row.get('column_description', '')
    } for _, row in df.iterrows()]
    return json.dumps({
        "source_name": "internal",
        "schema_name": "prod",
        "table_name": prod_table_name,
        "table_description": table_desc,
        "columns": columns,
        "primary_keys": pk_list,
        "foreign_keys": [],
        "serial_columns": []
    }, indent=4)

def generate_etl_json(df, stream_partition, source_name, source_table, target_table):
    transforms = []
    for _, row in df.iterrows():
        src = to_snake_case(row['source_column'])
        tgt = to_snake_case(row['target_column'])
        src_dtype = row['datatype'].lower()
        tgt_dtype = row['target_datatype'].lower()

        if src_dtype == tgt_dtype:
            gen_type = "mapping"
            gen_kwargs = {"variable": src}
        else:
            gen_type = "cast"
            gen_kwargs = {"variable": src, "to_type": tgt_dtype}
            if tgt_dtype == "date":
                gen_kwargs["dt_format"] = "%Y-%m-%d"

        transforms.append({
            "cell_name": tgt,
            "generator": {
                "generator_type": gen_type,
                "generator_kwargs": gen_kwargs
            }
        })

    return json.dumps({
        "etl_target": "RDS",
        "data_source": source_name,
        "source_name": "" + to_snake_case(source_table.split(".")[-1]),
        "target_name": to_snake_case(target_table),
        "stream_partition": stream_partition,
        "process_deletes": False,
        "transforms": transforms,
        "lookups": [],
        "sequencing": {
            "event_timestamp": {
                "generator_type": "cast",
                "generator_kwargs": {
                    "variable": {
                        "generator_type": "convert_to_mul_batch_date_time",
                        "generator_kwargs": {"variable": "timestamp"}
                    },
                    "to_type": "timestamp"
                }
            },
            "event_sequencer": {
                "generator_type": "dms_header_sequencer",
                "generator_kwargs": {"variable": "sequence_num"}
            }
        },
        "upsert": {
            "upsert_type": "primary_key",
            "upsert_kwargs": {}
        },
        "storage_format": "csv"
    }, indent=4)

def generate_sample_value(data_type):
    dt = data_type.lower()
    if dt in ["string", "varchar"]: return ""
    if dt in ["integer", "int"]: return "1"
    if dt == "boolean": return False
    if dt == "date": return str(date.today())
    if dt == "timestamp": return "2023-01-01T00:00:00"
    return ""

def generate_test_py(stage_df, prod_df):
    stage_data = {to_snake_case(row['source_column']): generate_sample_value("string") for _, row in stage_df.iterrows()}
    if 'timestamp' not in stage_data:
        stage_data['timestamp'] = "2020-12-23T06:17:13"
    if 'sequence_num' not in stage_data:
        stage_data['sequence_num'] = "20241211080934730000000000000030745"
    stage_data['sequencing'] = {
        "event_timestamp": 1608704233.0,
        "event_sequencer": "20241211080934730000000000000030745"
    }

    prod_data = {
        to_snake_case(row['target_column']): generate_sample_value(row['target_datatype'])
        for _, row in prod_df.iterrows()
    }

    return f"""from datetime import date
from test.fixtures.config_test_cases.obj import ConfigTestData

test_data = ConfigTestData(
    stage_data={json.dumps(stage_data, indent=4)},
    prod_data={json.dumps(prod_data, indent=4)},
    expected_lookup_defaults={{}},
    expected_lookup_conditions={{}},
    lookups={{}},
    expected_lookups={{}}
)
"""

def generate_raw_json(raw_df):
    rows = []
    for _, row in raw_df.head(2).iterrows():
        rows.append({to_snake_case(k): (v if pd.notnull(v) else "") for k, v in row.items()})
    return json.dumps(rows, indent=4)

# --- Streamlit UI ---
st.set_page_config(page_title="Streaming in One Click", layout="wide")
st.title("Streaming Config Generator")

uploaded_sttm = st.file_uploader("Upload your STTM File (CSV or Excel)", type=["csv", "xlsx"])
uploaded_raw = st.file_uploader("Upload your Raw CSV Data file (first 2 rows used)", type=["csv"])

metadata, sttm_df = {}, None

if uploaded_sttm:
    try:
        if uploaded_sttm.name.endswith(".csv"):
            metadata, sttm_df = extract_metadata_and_data(uploaded_sttm, "csv")
            st.success("✅ CSV STTM parsed with metadata.")

        elif uploaded_sttm.name.endswith(".xlsx"):
            metadata, sttm_df = extract_metadata_and_data(uploaded_sttm, "xlsx")
            st.success("✅ Excel STTM parsed with metadata.")

        if sttm_df is not None and not sttm_df.empty:
            sttm_df = clean_and_select(sttm_df)
            st.write("Columns in STTM after cleaning:", sttm_df.columns.tolist())

            required_cols = ['source_column', 'datatype', 'target_column', 'target_datatype', 'column_description']
            if all(col in sttm_df.columns for col in required_cols):
                st.markdown("### Preview your STTM data")
                st.dataframe(sttm_df[required_cols])
            else:
                st.error("Required columns are missing from the STTM file.")
                st.stop()

            source_table = metadata.get("lake_table", sttm_df['source_table'].iloc[0])
            target_table = metadata.get("hub_table", sttm_df['target_table'].iloc[0])
            default_stage_table_name = "at_" + to_snake_case(source_table.split(".")[-1])
            default_prod_table_name = to_snake_case(target_table)
            default_source_name = to_snake_case(metadata.get("source_system", source_table.split(".")[0]))

            stage_table_name = st.text_input("Enter Stage Table Name", value=default_stage_table_name)
            prod_table_name = st.text_input("Enter Prod Table Name", value=default_prod_table_name)
            source_name = st.text_input("Enter Source Name", value=default_source_name)
            table_description = st.text_area("Enter Table Description", value=metadata.get("table_description", "Auto-generated from STTM"))
            target_cols = [to_snake_case(c) for c in sttm_df['target_column'].tolist()]
            pk_cols = st.multiselect("Select Primary Key Column(s)", options=target_cols, default=target_cols[:2])
            stream_partition = st.text_input("Enter Stream Partition", value=metadata.get("stream_partition", "default_partition"))

            raw_json = None
            if uploaded_raw:
                raw_df = pd.read_csv(uploaded_raw)
                raw_json = generate_raw_json(raw_df)
                st.subheader("Extracted Raw Data (First 2 rows)")
                st.code(raw_json, language="json")

            if st.button("Generate Config Files"):
                if not pk_cols:
                    st.error("Please select at least one Primary Key column.")
                else:
                    stage_json = generate_stage_json(sttm_df, pk_cols, stage_table_name, source_name)
                    prod_json = generate_prod_json(sttm_df, pk_cols, prod_table_name, table_description)
                    etl_json = generate_etl_json(sttm_df, stream_partition, source_name, source_table, target_table)
                    test_py = generate_test_py(sttm_df, sttm_df)

                    st.subheader("Stage JSON")
                    st.code(stage_json, language="json")

                    st.subheader("Prod JSON")
                    st.code(prod_json, language="json")

                    st.subheader("ETL JSON")
                    st.code(etl_json, language="json")

                    st.subheader("Test Python File")
                    st.code(test_py, language="python")

                    if raw_json:
                        st.subheader("Raw Data JSON")
                        st.code(raw_json, language="json")

    except Exception as e:
        st.error(f"Error: {e}")
else:
    st.info("Please upload a STTM file to begin.")
