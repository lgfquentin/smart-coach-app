import sys
import os
import time

# Add root directory to path to allow imports from src
sys.path.append(os.getcwd())

from src.database.client import DatabaseClient

def wait_for_db(retries=10, delay=2):
    """Wait for the database to be ready."""
    client = DatabaseClient()
    for i in range(retries):
        try:
            with client.get_connection() as conn:
                conn.execute("SELECT 1")
            print("Database is ready!")
            return True
        except Exception as e:
            print(f"Waiting for database... ({i+1}/{retries}) - Error: {e}")
            time.sleep(delay)
    return False

def main():
    print("Initializing Database...")
    if not wait_for_db():
        print("Could not connect to database. Is Docker running?")
        sys.exit(1)
        
    client = DatabaseClient()
    schema_path = os.path.join(os.getcwd(), 'src', 'database', 'schema.sql')
    
    try:
        client.init_schema(schema_path)
        print("Schema successfully applied!")
        
        # Test: Create a dummy user if none exists
        with client.get_connection() as conn:
            user = conn.execute("SELECT * FROM users LIMIT 1").fetchone()
            if not user:
                print("Creating default test user...")
                client.create_user(
                    name="Test Athlete", 
                    email="test@smartcoach.com",
                    ftp=250,
                    hr_max=190,
                    hr_rest=50,
                    weight_kg=70.0
                )
                print("Default user created.")
                
    except Exception as e:
        print(f"Initialization failed: {e}")
        sys.exit(1)

if __name__ == "__main__":
    main()
