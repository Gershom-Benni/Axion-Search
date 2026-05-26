"""
migrate_to_opensearch.py — Batch migrate 5.8 lakh pages from SQLite to native OpenSearch
"""

import sqlite3
import time
import sys
from opensearchpy import OpenSearch, helpers

# ── Configuration ────────────────────────────────────────────────────────────
DB_PATH = "index.db"
OPENSEARCH_HOST = "localhost"
OPENSEARCH_PORT = 9200
INDEX_NAME = "web_pages"
BATCH_SIZE = 2000  # Sweet spot for fast network transfer without blowing up RAM

def main():
    print("Initializing OpenSearch migration client...")
    
    # 1. Connect to local non-SSL OpenSearch instance
    client = OpenSearch(
        hosts=[{"host": OPENSEARCH_HOST, "port": OPENSEARCH_PORT}],
        use_ssl=False,
        verify_certs=False,
        ssl_show_warn=False
    )

    # Verify connection before pulling heavy data
    if not client.ping():
        print("ERROR: Could not connect to OpenSearch at http://localhost:9200.")
        print("Please verify the service is running using: sudo systemctl status opensearch")
        sys.exit(1)

    # 2. Connect to your 19 GB SQLite database
    try:
        db = sqlite3.connect(DB_PATH)
        cursor = db.cursor()
    except sqlite3.Error as e:
        print(f"ERROR: Failed to open SQLite database at {DB_PATH}: {e}")
        sys.exit(1)

    # 3. Setup Index Target Mapping (Optimized for performance and searchability)
    mapping = {
        "settings": {
            "index": {
                "number_of_shards": 1,      # Single-node setup performance optimization
                "number_of_replicas": 0,    # No backup nodes needed on a home server
                "refresh_interval": "30s"   # Slow down refreshes during bulk load for speed
            }
        },
        "mappings": {
            "properties": {
                "url": {"type": "keyword"}, # Exact match matching index (untokenized)
                "title": {"type": "text", "analyzer": "standard"},
                "body": {"type": "text", "analyzer": "standard"},
                "depth": {"type": "integer"},
                "crawled_at": {"type": "long"}
            }
        }
    }

    # Drop index if you ever need a clean reset, otherwise build fresh
    if not client.indices.exists(index=INDEX_NAME):
        client.indices.create(index=INDEX_NAME, body=mapping)
        print(f"Created targeted index mapping: '{INDEX_NAME}'")
    else:
        print(f"Target index '{INDEX_NAME}' already exists. Appending rows...")

    # 4. Stream generator from SQLite to prevent memory leakage
    cursor.execute("SELECT url, title, body, depth, crawled_at FROM pages")
    
    def doc_generator():
        count = 0
        while True:
            rows = cursor.fetchmany(BATCH_SIZE)
            if not rows:
                break
            for row in rows:
                yield {
                    "_index": INDEX_NAME,
                    "_source": {
                        "url": row[0],
                        "title": row[1],
                        "body": row[2],
                        "depth": row[3],
                        "crawled_at": row[4]
                    }
                }
            count += len(rows)
            # Live progress bar ticking in terminal
            print(f"-> Buffered and staging {count:,} pages...", end="\r")

    print("\nStarting high-speed bulk migration to OpenSearch...")
    start_time = time.time()
    
    try:
        # 5. Use OpenSearch streaming bulk manager
        success, errors = helpers.bulk(
            client, 
            doc_generator(), 
            chunk_size=BATCH_SIZE, 
            raise_on_error=False,
            request_timeout=60
        )
        
        end_time = time.time()
        elapsed = end_time - start_time
        
        # Reset index refresh interval back to realtime search speed
        client.indices.put_settings(
            index=INDEX_NAME,
            body={"index": {"refresh_interval": "1s"}}
        )

        print("\n" + "="*50)
        print(" MIGRATION EXECUTION COMPLETE ")
        print("="*50)
        print(f"Time Taken       : {int(elapsed // 60)}m {int(elapsed % 60)}s")
        print(f"Indexed Records  : {success:,} pages")
        print(f"Error Count      : {len(errors) if isinstance(errors, list) else 0}")
        print("="*50)

    except Exception as e:
        print(f"\nMigration interrupted by a critical fault: {e}")
    finally:
        db.close()

if __name__ == "__main__":
    main()