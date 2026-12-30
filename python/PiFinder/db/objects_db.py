import PiFinder.utils as utils
from sqlite3 import Connection, Cursor
from typing import Tuple, DefaultDict, List, Dict, Optional
from PiFinder.db.db import Database
from collections import defaultdict
import logging
import time


class ObjectsDatabase(Database):
    def __init__(self, db_path=utils.pifinder_db):
        conn, cursor = self.get_database(db_path)
        super().__init__(conn, cursor, db_path)
        self.bulk_mode = False

        self._ensure_catalog_object_indexes()

    def _ensure_catalog_object_indexes(self) -> None:
        """
        Backfills the catalog_objects indexes on an already-built database.

        The shipped objects.db carries these indexes, so this is normally a
        no-op. It exists for the databases that don't come from the shipped
        file: ones built by a catalog import predating the indexes, or carried
        across an update that replaces code without replacing the DB.
        create_tables() only runs at import time, so nothing else would ever
        add them.

        Building them takes ~100ms once; thereafter the sqlite_master check
        below costs a fraction of a millisecond, so this is safe to run on
        every open.

        Failure is not fatal: several processes open this DB and may race for
        the write lock, and the DB may sit on read-only media. Either way the
        queries still return correct results -- just slowly, exactly as before
        -- so we log and carry on rather than taking startup down with us.
        """
        try:
            present = self.cursor.execute(
                """
                select count(*) as n from sqlite_master
                where type = 'index' and name in (
                    'idx_catalog_objects_object_id',
                    'idx_catalog_objects_code_sequence'
                )
                """
            ).fetchone()["n"]
            if present == 2:
                return

            logging.info("Building catalog_objects indexes (one time)...")
            start = time.monotonic()
            # Another process may be building them right now; wait rather than
            # failing outright.
            self.cursor.execute("PRAGMA busy_timeout = 30000;")
            self.create_catalog_object_indexes()
            self.conn.commit()
            logging.info(
                "Built catalog_objects indexes in %.1fs", time.monotonic() - start
            )
        except Exception:
            logging.warning(
                "Could not build catalog_objects indexes; "
                "catalog lookups will be slower",
                exc_info=True,
            )

    def create_tables(self):
        # Create objects table
        self.cursor.execute(
            """
            CREATE TABLE IF NOT EXISTS objects (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                obj_type TEXT,
                ra NUMERIC,
                dec NUMERIC,
                const TEXT,
                size TEXT,
                mag TEXT,
                surface_brightness NUMERIC
            );
        """
        )

        # Create names table
        self.cursor.execute(
            """
            CREATE TABLE IF NOT EXISTS names (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                object_id INTEGER,
                common_name TEXT,
                origin TEXT,
                FOREIGN KEY (object_id) REFERENCES objects(id)
            );
        """
        )

        # Create indexes on names table for faster lookups
        self.cursor.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_names_object_id
            ON names(object_id);
            """
        )
        self.cursor.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_names_common_name
            ON names(common_name);
            """
        )

        # Create catalogs table
        self.cursor.execute(
            """
            CREATE TABLE IF NOT EXISTS catalogs (
                catalog_code TEXT PRIMARY KEY,
                max_sequence INT,
                desc TEXT
            );
        """
        )

        # Create catalog_objects table
        self.cursor.execute(
            """
            CREATE TABLE IF NOT EXISTS catalog_objects (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                object_id INTEGER,
                catalog_code TEXT,
                sequence INTEGER,
                description TEXT,
                FOREIGN KEY (object_id) REFERENCES objects(id),
                FOREIGN KEY (catalog_code) REFERENCES catalogs(catalog_code)
            );
        """
        )

        self.create_catalog_object_indexes()

        # Create images_objects table
        self.cursor.execute(
            """
            CREATE TABLE IF NOT EXISTS object_images (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                object_id INTEGER,
                image_name TEXT,
                FOREIGN KEY (object_id) REFERENCES objects(id)
            );
        """
        )

        # Commit changes to the database
        self.conn.commit()

    def create_catalog_object_indexes(self) -> None:
        """
        Creates the catalog_objects lookup indexes.

        Both directions of the sky-object <-> catalog-listing mapping are hot
        paths: get_catalog_objects_by_object_id() (an object's sibling
        listings, e.g. M 31 / NGC 224) and get_catalog_object_by_sequence()
        (resolving a listing back to its sky object, as the observed-objects
        cache does for every logged listing). Unindexed, each is a full scan of
        ~151k rows -- ~6ms on a laptop and far worse on a Pi's SD card, paid
        per call.
        """
        self.cursor.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_catalog_objects_object_id
            ON catalog_objects(object_id);
            """
        )
        self.cursor.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_catalog_objects_code_sequence
            ON catalog_objects(catalog_code, sequence);
            """
        )

    def get_pifinder_database(self) -> Tuple[Connection, Cursor]:
        return self.get_database(utils.pifinder_db)

    def destroy_tables(self):
        tables = ["catalog_objects", "names", "object_images", "objects", "catalogs"]
        for table in tables:
            self.cursor.execute(f"DROP TABLE IF EXISTS {table};")
        self.conn.commit()

    # ---- OBJECTS methods ----

    def insert_object(
        self, obj_type, ra, dec, const, size, mag, surface_brightness=None
    ):
        logging.debug(
            f"Inserting object {obj_type}, {ra}, {dec}, {const}, {size}, {mag}, {surface_brightness}"
        )
        self.cursor.execute(
            """
            INSERT INTO objects (obj_type, ra, dec, const, size, mag, surface_brightness)
            VALUES (?, ?, ?, ?, ?, ?, ?);
        """,
            (obj_type, ra, dec, const, size, mag, surface_brightness),
        )
        if not self.bulk_mode:
            self.conn.commit()
        return self.cursor.lastrowid

    def get_objects(self):
        """Combines objects and object_images tables"""
        self.cursor.execute(
            """
                SELECT objects.*,image_name FROM objects
                LEFT JOIN object_images on object_id=objects.id;
            """
        )
        return self.cursor.fetchall()

    def get_object_by_id(self, object_id):
        self.cursor.execute("SELECT * FROM objects WHERE id = ?;", (object_id,))
        return self.cursor.fetchone()

    def update_object_by_id(self, object_id, **kwargs):
        columns = ", ".join([f"{key} = ?" for key in kwargs])
        values = list(kwargs.values())
        values.append(object_id)
        self.cursor.execute(f"UPDATE objects SET {columns} WHERE id = ?;", values)
        self.conn.commit()

    # ---- NAMES methods ----

    def insert_name(self, object_id, common_name, origin=""):
        common_name = common_name.strip()
        if common_name == "":
            logging.debug(f"Skipping empty name for {object_id}")
            return
        logging.debug(f"Inserting name {common_name} into {object_id}")
        self.cursor.execute(
            """
            INSERT INTO names (object_id, common_name, origin)
            VALUES (?, ?, ?);
        """,
            (object_id, common_name, origin),
        )
        if not self.bulk_mode:
            self.conn.commit()

    def get_name_by_object_id(self, object_id):
        self.cursor.execute("SELECT * FROM names WHERE object_id = ?;", (object_id,))
        return self.cursor.fetchone()

    def get_names_by_object_id(self, object_id) -> List[str]:
        """
        Every common name for one object, in insertion order and
        deduplicated -- the "also known as" list for a single object,
        without building the map of every object's names.
        """
        self.cursor.execute(
            "SELECT common_name FROM names WHERE object_id = ? ORDER BY rowid;",
            (object_id,),
        )
        names: List[str] = []
        for row in self.cursor.fetchall():
            name = row["common_name"]
            if name and name not in names:
                names.append(name)
        return names

    def get_object_id_to_names(self) -> DefaultDict[int, List[str]]:
        """
        Returns a dictionary of object_id: [common_name, common_name, ...]
        duplicates are removed.
        """
        start_time = time.monotonic()
        logging.info("Starting get_object_id_to_names query...")

        query_start = time.monotonic()
        self.cursor.execute("SELECT object_id, common_name FROM names ORDER BY rowid;")
        results = self.cursor.fetchall()
        query_time = time.monotonic() - query_start
        logging.info(
            f"Database query took {query_time:.2f}s, returned {len(results)} rows"
        )

        process_start = time.monotonic()
        name_dict = defaultdict(list)
        for object_id, common_name in results:
            name_dict[object_id].append(common_name.strip())
        for object_id in name_dict:
            name_dict[object_id] = list(dict.fromkeys(name_dict[object_id]))
        process_time = time.monotonic() - process_start
        logging.info(
            f"Processing took {process_time:.2f}s, created {len(name_dict)} object entries"
        )

        total_time = time.monotonic() - start_time
        logging.info(f"get_object_id_to_names total time: {total_time:.2f}s")
        return name_dict

    def search_common_names(self, search_term):
        self.cursor.execute(
            "SELECT * FROM names WHERE common_name LIKE ?;", (f"%{search_term}%",)
        )
        return self.cursor.fetchall()

    def get_name_to_object_id(self, id_to_names_dict=None) -> Dict[str, int]:
        """
        Returns a dictionary of common_name: object_id
        """
        if id_to_names_dict is None:
            other_dict = self.get_object_id_to_names()
        else:
            other_dict = id_to_names_dict
        result_dict = defaultdict(int)
        for k, v in other_dict.items():
            for name in v:
                result_dict[name] = k
        return result_dict

    # ---- CATALOGS methods ----

    def insert_catalog(self, catalog_code, max_sequence, desc):
        self.cursor.execute(
            """
            INSERT INTO catalogs (catalog_code, max_sequence, desc)
            VALUES (?, ?, ?);
        """,
            (catalog_code, max_sequence, desc),
        )
        self.conn.commit()

    def get_catalog_by_code(self, catalog_code):
        self.cursor.execute(
            "SELECT * FROM catalogs WHERE catalog_code = ?;", (catalog_code,)
        )
        return self.cursor.fetchone()

    def get_catalogs(self):
        self.cursor.execute("SELECT * FROM catalogs;")
        return self.cursor.fetchall()

    def get_catalogs_dict(self) -> Dict[str, Dict]:
        rows = self.get_catalogs()
        result = {}

        for row in rows:
            catalog_code = row[
                "catalog_code"
            ]  # Assuming 'catalog_code' is a column in your rows
            row_dict = dict(row)
            result[catalog_code] = row_dict
        return result

    # ---- CATALOG_OBJECTS methods ----

    def insert_catalog_object(self, object_id, catalog_code, sequence, description):
        logging.debug(
            f"Inserting catalog object '{object_id=}' into '{catalog_code=}-{sequence=}', {description=}"
        )
        self.cursor.execute(
            """
            INSERT INTO catalog_objects (object_id, catalog_code, sequence, description)
            VALUES (?, ?, ?, ?);
        """,
            (object_id, catalog_code, sequence, description),
        )
        if not self.bulk_mode:
            self.conn.commit()

    def get_catalog_objects_by_object_id(self, object_id):
        self.cursor.execute(
            "SELECT * FROM catalog_objects WHERE object_id = ?;", (object_id,)
        )
        return self.cursor.fetchall()

    def get_catalog_object_by_sequence(self, catalog_code, sequence):
        self.cursor.execute(
            "SELECT * FROM catalog_objects WHERE catalog_code = ? and sequence = ?;",
            (catalog_code, sequence),
        )
        return self.cursor.fetchone()

    def get_object_ids_by_listings(
        self, listings: List[Tuple[str, int]]
    ) -> Dict[Tuple[str, int], Optional[int]]:
        """
        Maps many listings to their object ids in one pass.

        Each listing is a (catalog_code, sequence) pair. Listings with no row
        are absent from the result; a listing whose row carries a NULL
        object_id maps to None, since the column is nullable. Keys come back
        as the DB stored them, so a caller passing a sequence of a different
        type than the column holds gets the stored form back, not what it
        passed in.

        Grouped by catalog code, one query per catalog (chunked so the
        statement stays inside SQLite's variable limit). The grouping is what
        makes idx_catalog_objects_code_sequence usable: SQLite drives that
        index from an equality on catalog_code plus an IN list on sequence,
        so each listing costs a probe. Do not fold this back into a single
        `(catalog_code, sequence) IN (VALUES ...)` -- SQLite cannot drive a
        two-column index from a row-value list, and falls back to scanning
        the whole of every catalog named in the list. With WDS holding ~131k
        of the ~151k rows, a single logged double star would then cost more
        than the per-listing lookups this replaces.
        """
        result: Dict[Tuple[str, int], Optional[int]] = {}
        sequences_by_catalog: DefaultDict[str, List[int]] = defaultdict(list)
        for catalog_code, sequence in listings:
            sequences_by_catalog[catalog_code].append(sequence)

        chunk_size = 400
        for catalog_code, sequences in sequences_by_catalog.items():
            for start in range(0, len(sequences), chunk_size):
                chunk = sequences[start : start + chunk_size]
                placeholders = ",".join(["?"] * len(chunk))
                self.cursor.execute(
                    "SELECT catalog_code, sequence, object_id FROM catalog_objects "
                    f"WHERE catalog_code = ? AND sequence IN ({placeholders});",
                    [catalog_code, *chunk],
                )
                for row in self.cursor.fetchall():
                    result[(row["catalog_code"], row["sequence"])] = row["object_id"]
        return result

    def get_catalog_objects_by_catalog_code(self, catalog_code):
        self.cursor.execute(
            "SELECT * FROM catalog_objects WHERE catalog_code = ?;", (catalog_code,)
        )
        return self.cursor.fetchall()

    def get_catalog_objects(self):
        start_time = time.monotonic()
        logging.info("Starting get_catalog_objects query...")

        self.cursor.execute("SELECT * FROM catalog_objects;")
        results = self.cursor.fetchall()

        total_time = time.monotonic() - start_time
        logging.info(
            f"get_catalog_objects took {total_time:.2f}s, returned {len(results)} rows"
        )
        return results

    def get_priority_catalog_joined(self, priority_codes=("NGC", "IC", "M")):
        """Combined JOIN query: catalog_objects + objects for priority catalogs only."""
        start_time = time.monotonic()
        placeholders = ",".join("?" * len(priority_codes))
        self.cursor.execute(
            f"""
            SELECT co.id, co.object_id, co.catalog_code, co.sequence, co.description,
                   o.ra, o.dec, o.obj_type, o.const, o.size, o.mag, o.surface_brightness
            FROM catalog_objects co
            JOIN objects o ON co.object_id = o.id
            WHERE co.catalog_code IN ({placeholders})
            """,
            priority_codes,
        )
        rows = self.cursor.fetchall()
        elapsed = time.monotonic() - start_time
        logging.info(
            f"get_priority_catalog_joined took {elapsed:.2f}s, returned {len(rows)} rows"
        )
        return rows

    def get_priority_names(self, priority_codes=("NGC", "IC", "M")):
        """Get names only for objects in priority catalogs (much smaller than full names table)."""
        start_time = time.monotonic()
        placeholders = ",".join("?" * len(priority_codes))
        self.cursor.execute(
            f"""
            SELECT n.object_id, n.common_name FROM names n
            WHERE n.object_id IN (
                SELECT DISTINCT co.object_id FROM catalog_objects co
                WHERE co.catalog_code IN ({placeholders})
            )
            """,
            priority_codes,
        )
        results = self.cursor.fetchall()
        name_dict = defaultdict(list)
        for object_id, common_name in results:
            name_dict[object_id].append(common_name.strip())
        for object_id in name_dict:
            name_dict[object_id] = list(set(name_dict[object_id]))
        elapsed = time.monotonic() - start_time
        logging.info(
            f"get_priority_names took {elapsed:.2f}s, {len(results)} rows for {len(name_dict)} objects"
        )
        return name_dict

    # ---- IMAGES_OBJECTS methods ----
    def insert_image_object(self, object_id, image_name):
        self.cursor.execute(
            """
            INSERT INTO object_images(object_id, image_name)
            VALUES (?, ?);
        """,
            (object_id, image_name),
        )
        self.conn.commit()

    # Generic delete method for all tables
    def delete_by_id(self, table, record_id):
        self.cursor.execute(f"DELETE FROM {table} WHERE id = ?;", (record_id,))
        self.conn.commit()

    def delete_catalog_by_code(self, catalog_code):
        # First, delete related entries in catalog_objects to maintain foreign key integrity
        self.cursor.execute(
            "DELETE FROM catalog_objects WHERE catalog_code = ?;", (catalog_code,)
        )
        # Now, delete the catalog
        self.cursor.execute(
            "DELETE FROM catalogs WHERE catalog_code = ?;", (catalog_code,)
        )
        self.conn.commit()

    def close(self):
        self.conn.close()
