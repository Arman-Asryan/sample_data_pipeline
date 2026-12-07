"""utils.py - config parsing, templating, helpers. No file system or DB beyond tmp_path/mocks."""
from __future__ import annotations

import datetime as dt
import uuid
from unittest import mock

import pyodbc
import pytest

import utils

CFG = """\
[local]
server = localhost
port = 1433
database = ORDER_DDS
auth = windows
username =
password =
driver = ODBC Driver 18 for SQL Server

[docker]
server = dockerhost
port = 14333
database = ORDER_DDS
auth = sql
username = sa
password = from_file
driver = ODBC Driver 18 for SQL Server

[pipeline]
source_file = data/x.xlsx
max_invalid_ratio = 0.1
"""


@pytest.fixture
def cfg_file(tmp_path):
    path = tmp_path / "cfg.cfg"
    path.write_text(CFG, encoding="utf-8")
    return path


class TestModes:
    def test_default_is_local(self):
        assert utils.resolve_mode(None, env={}) == "local"

    def test_env_selects_mode_and_argument_wins(self):
        assert utils.resolve_mode(None, env={"PIPELINE_MODE": "Docker"}) == "docker"
        assert utils.resolve_mode("local", env={"PIPELINE_MODE": "docker"}) == "local"

    def test_unknown_mode(self):
        with pytest.raises(ValueError, match="Unknown mode"):
            utils.resolve_mode("cloud", env={})


class TestParseDbConfig:
    def test_local_section_uses_windows_auth_without_password(self, cfg_file):
        cfg = utils.parse_db_config(cfg_file, "local", env={})
        assert cfg["mode"] == "local" and cfg["auth"] == "windows" and cfg["port"] == "1433"
        assert cfg["server"] == "localhost" and not cfg["password"]

    def test_docker_section(self, cfg_file):
        cfg = utils.parse_db_config(cfg_file, "docker", env={})
        assert cfg["mode"] == "docker" and cfg["server"] == "dockerhost" and cfg["port"] == "14333"
        assert cfg["password"] == "from_file"

    def test_mode_from_environment(self, cfg_file):
        assert utils.parse_db_config(cfg_file, env={"PIPELINE_MODE": "docker"})["mode"] == "docker"

    def test_docker_env_overrides_apply_only_to_docker(self, cfg_file):
        env = {"MSSQL_SERVER": "sqlserver", "MSSQL_PORT": "1433", "MSSQL_SA_PASSWORD": "secret"}
        docker = utils.parse_db_config(cfg_file, "docker", env=env)
        assert (docker["server"], docker["port"], docker["password"]) == ("sqlserver", "1433", "secret")
        local = utils.parse_db_config(cfg_file, "local", env=env)   # docker variables must never leak into local mode
        assert (local["server"], local["port"], local["password"]) == ("localhost", "1433", "")

    def test_local_env_overrides(self, cfg_file):
        env = {"LOCAL_MSSQL_SERVER": "box\\SQLEXPRESS", "LOCAL_MSSQL_PORT": "", "LOCAL_MSSQL_AUTH": "sql",
               "LOCAL_MSSQL_USER": "me", "LOCAL_MSSQL_PASSWORD": "pw"}
        cfg = utils.parse_db_config(cfg_file, "local", env=env)
        assert cfg["server"] == "box\\SQLEXPRESS" and cfg["auth"] == "sql" and cfg["username"] == "me"

    def test_explicit_overrides_win_and_none_is_ignored(self, cfg_file):
        cfg = utils.parse_db_config(cfg_file, "docker", env={}, overrides={"database": "ORDER_DDS_TEST", "port": None})
        assert cfg["database"] == "ORDER_DDS_TEST" and cfg["port"] == "14333"

    def test_missing_file(self, tmp_path):
        with pytest.raises(FileNotFoundError):
            utils.parse_db_config(tmp_path / "nope.cfg", "local", env={})

    def test_empty_config(self, tmp_path):
        empty = tmp_path / "empty.cfg"
        empty.write_text("", encoding="utf-8")
        with pytest.raises(ValueError, match="no \\[local\\]"):
            utils.parse_db_config(empty, "local", env={})

    def test_sql_auth_requires_password_with_hint(self, tmp_path):
        path = tmp_path / "c.cfg"
        path.write_text(CFG.replace("password = from_file", "password ="), encoding="utf-8")
        with pytest.raises(ValueError, match="MSSQL_SA_PASSWORD"):
            utils.parse_db_config(path, "docker", env={})

    def test_invalid_auth(self, cfg_file):
        with pytest.raises(ValueError, match="auth must be"):
            utils.parse_db_config(cfg_file, "local", env={"LOCAL_MSSQL_AUTH": "kerberos"})

    def test_pipeline_settings_defaults_and_values(self, cfg_file, tmp_path):
        settings = utils.parse_pipeline_settings(cfg_file)
        assert settings["max_invalid_ratio"] == 0.1
        assert settings["source_file"] == utils.PROJECT_ROOT / "data/x.xlsx"
        bare = tmp_path / "bare.cfg"
        bare.write_text("[local]\nserver=a\n", encoding="utf-8")
        assert utils.parse_pipeline_settings(bare)["max_invalid_ratio"] == 0.2

    def test_shipped_config_has_both_modes_on_different_ports(self):
        local = utils.parse_db_config(mode="local", env={})
        docker = utils.parse_db_config(mode="docker", env={"MSSQL_SA_PASSWORD": "x"})
        assert local["auth"] == "windows" and docker["auth"] == "sql"
        assert local["port"] != docker["port"]            # a local install can never collide with the container

    def test_describe_target_has_no_secrets(self):
        text = utils.describe_target({"mode": "docker", "server": "s", "port": "1", "database": "d", "auth": "sql",
                                      "password": "TOPSECRET"})
        assert "TOPSECRET" not in text and "mode=docker" in text


class TestConnection:
    BASE = {"driver": "D", "server": "s", "port": "1", "database": "db", "username": "u", "password": "p;w}d",
            "auth": "sql"}

    def test_sql_auth_string_escapes_password(self):
        conn_str = utils.build_connection_string(self.BASE)
        assert "PWD={p;w}}d};" in conn_str and "SERVER=s,1;" in conn_str and "DRIVER={D};" in conn_str
        assert "Trusted_Connection" not in conn_str

    def test_windows_auth_string_has_no_credentials(self):
        conn_str = utils.build_connection_string({**self.BASE, "auth": "windows"})
        assert "Trusted_Connection=yes;" in conn_str and "UID=" not in conn_str and "PWD=" not in conn_str

    def test_named_instance_without_port(self):
        conn_str = utils.build_connection_string({**self.BASE, "server": "box\\SQLEXPRESS", "port": ""})
        assert "SERVER=box\\SQLEXPRESS;" in conn_str

    def test_database_override_for_master(self):
        assert "DATABASE=master;" in utils.build_connection_string(self.BASE, database="master")

    def test_get_connection_passes_autocommit_and_timeout(self):
        with mock.patch("utils.pyodbc.connect") as connect:
            utils.get_connection({**self.BASE, "login_timeout": "5"}, autocommit=True)
        assert connect.call_args.kwargs == {"autocommit": True, "timeout": 5}

    def test_get_connection_propagates_pyodbc_error(self):
        with mock.patch("utils.pyodbc.connect", side_effect=pyodbc.Error("08001", "cannot connect")):
            with pytest.raises(pyodbc.Error):
                utils.get_connection(self.BASE)


class TestRunDdlScripts:
    def test_executes_every_batch_against_master_with_database_substituted(self, tmp_path):
        (tmp_path / "a.sql").write_text("CREATE DATABASE ORDER_DDS;\nGO\nUSE ORDER_DDS;\nGO\n", encoding="utf-8")
        (tmp_path / "b.sql").write_text("SELECT 'ORDER_DDS';\nGO\n", encoding="utf-8")
        conn = mock.MagicMock()
        with mock.patch("utils.get_connection", return_value=conn) as get_conn:
            utils.run_ddl_scripts({"database": "MY_DDS"}, tmp_path, scripts=("a.sql", "b.sql"))
        assert get_conn.call_args.kwargs == {"autocommit": True, "database": "master"}
        executed = [c.args[0] for c in conn.cursor.return_value.execute.call_args_list]
        assert executed == ["CREATE DATABASE MY_DDS;", "USE MY_DDS;", "SELECT 'MY_DDS';"]
        conn.close.assert_called_once()

    def test_closes_connection_on_error(self, tmp_path):
        (tmp_path / "a.sql").write_text("SELECT 1;", encoding="utf-8")
        conn = mock.MagicMock()
        conn.cursor.return_value.execute.side_effect = pyodbc.Error("42000", "denied")
        with mock.patch("utils.get_connection", return_value=conn):
            with pytest.raises(pyodbc.Error):
                utils.run_ddl_scripts({"database": "D"}, tmp_path, scripts=("a.sql",))
        conn.close.assert_called_once()

    def test_rejects_unsafe_database_name(self, tmp_path):
        with pytest.raises(ValueError):
            utils.run_ddl_scripts({"database": "x];DROP DATABASE y;--"}, tmp_path)

    def test_missing_script(self, tmp_path):
        with mock.patch("utils.get_connection", return_value=mock.MagicMock()):
            with pytest.raises(FileNotFoundError):
                utils.run_ddl_scripts({"database": "D"}, tmp_path, scripts=("nope.sql",))

    def test_shipped_scripts_exist(self):
        for name in utils.DDL_SCRIPTS:
            assert (utils.INFRASTRUCTURE_DIR / name).is_file()


class TestSqlHelpers:
    def test_read_sql_file(self, tmp_path):
        path = tmp_path / "q.sql"
        path.write_text("SELECT 1;", encoding="utf-8")
        assert utils.read_sql_file(path) == "SELECT 1;"

    def test_read_sql_file_missing(self, tmp_path):
        with pytest.raises(FileNotFoundError):
            utils.read_sql_file(tmp_path / "missing.sql")

    def test_read_sql_file_empty(self, tmp_path):
        path = tmp_path / "e.sql"
        path.write_text("  \n", encoding="utf-8")
        with pytest.raises(ValueError):
            utils.read_sql_file(path)

    def test_read_sql_file_mocked_filesystem(self):
        with mock.patch("utils.Path.is_file", return_value=False):
            with pytest.raises(FileNotFoundError):
                utils.read_sql_file("whatever.sql")

    def test_render_sql_substitutes(self):
        out = utils.render_sql("SELECT * FROM [{database}].[{schema}].[{table}]", database="ORDER_DDS",
                               schema="dbo", table="Dim_X")
        assert out == "SELECT * FROM [ORDER_DDS].[dbo].[Dim_X]"

    @pytest.mark.parametrize("bad", ["x]; DROP TABLE y;--", "a b", "", "1abc", None, "x" * 200])
    def test_render_sql_rejects_unsafe_identifiers(self, bad):
        with pytest.raises(ValueError):
            utils.render_sql("{table}", table=bad)

    def test_render_sql_unknown_placeholder(self):
        with pytest.raises(KeyError):
            utils.render_sql("{database}.{nope}", database="a")

    def test_split_sql_batches(self):
        script = "USE a;\nGO\nSELECT 1;\n  go  \n\nSELECT 2;\nGO\n"
        assert utils.split_sql_batches(script) == ["USE a;", "SELECT 1;", "SELECT 2;"]


class TestMisc:
    def test_generate_uuid_is_unique_uuid4(self):
        a, b = utils.generate_uuid(), utils.generate_uuid()
        assert a != b and uuid.UUID(a).version == 4

    @pytest.mark.parametrize("value", [None, "", "  ", "2024-13-01", "01/02/2024", "20240101"])
    def test_parse_date_rejects(self, value):
        with pytest.raises(ValueError):
            utils.parse_date(value, "start_date")

    def test_parse_date_ok(self):
        assert utils.parse_date("1997-02-03") == dt.date(1997, 2, 3)
        assert utils.parse_date(dt.date(1997, 2, 3)) == dt.date(1997, 2, 3)
        assert utils.parse_date(dt.datetime(1997, 2, 3, 5)) == dt.date(1997, 2, 3)

    def test_chunked(self):
        assert list(utils.chunked([1, 2, 3, 4, 5], 2)) == [[1, 2], [3, 4], [5]]
        assert list(utils.chunked([], 3)) == []
        with pytest.raises(ValueError):
            list(utils.chunked([1], 0))

    def test_load_env_file_does_not_override(self, tmp_path, monkeypatch):
        env = tmp_path / ".env"
        env.write_text("# c\nA_NEW=1\nA_OLD='x'\nbad line\n", encoding="utf-8")
        monkeypatch.setenv("A_OLD", "keep")
        monkeypatch.delenv("A_NEW", raising=False)
        applied = utils.load_env_file(env)
        assert applied == {"A_NEW": "1"}
        assert utils.os.environ["A_OLD"] == "keep"
        monkeypatch.delenv("A_NEW", raising=False)

    def test_load_env_file_missing_is_ok(self, tmp_path):
        assert utils.load_env_file(tmp_path / "none.env") == {}


class TestReadExcel:
    @pytest.fixture
    def workbook(self, tmp_path):
        from openpyxl import Workbook

        wb = Workbook()
        ws = wb.active
        ws.title = "Things"
        ws.append(["ID", "Name", "When"])
        ws.append([1, "  a_x000D_\nb ", dt.datetime(2020, 1, 2)])
        ws.append([2, "", dt.datetime(2020, 1, 2, 5, 30)])
        ws.append([None, None, None])
        wb.create_sheet("Empty")
        path = tmp_path / "w.xlsx"
        wb.save(path)
        return path

    def test_reads_and_cleans(self, workbook):
        columns, rows = utils.read_excel_sheet(workbook, "Things")
        assert columns == ["ID", "Name", "When"]
        assert rows[0] == (1, "a\nb", dt.date(2020, 1, 2))
        assert rows[1] == (2, None, dt.datetime(2020, 1, 2, 5, 30))
        assert len(rows) == 2  # fully blank row dropped

    def test_missing_file(self, tmp_path):
        with pytest.raises(FileNotFoundError):
            utils.read_excel_sheet(tmp_path / "no.xlsx", "x")

    def test_missing_sheet(self, workbook):
        with pytest.raises(KeyError, match="Things"):
            utils.read_excel_sheet(workbook, "Nope")

    def test_empty_sheet(self, workbook):
        with pytest.raises(ValueError, match="empty"):
            utils.read_excel_sheet(workbook, "Empty")
