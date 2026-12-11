from postgrest.exceptions import APIError
from supabase import create_client, Client
from dotenv import load_dotenv
import os
from pandas import json_normalize
from libs.api import get_tracks_by_project_slug, get_all_rows

def get_project_records(client: Client, slug: str):
    """
    Fetches every record on the maps in a project, with the driver's
    matched profile_id, paginating in chunks of 1,000 rows.
    """
    all_data = []
    chunk_size = 1000
    start_index = 0

    print(f"Starting bulk fetch of records for project: '{slug}'...")

    while True:
        end_index = start_index + chunk_size - 1

        try:
            response = (
                client.rpc("get_project_records", {"target_project_slug": slug})
                .range(start_index, end_index)
                .execute()
            )

            chunk_data = response.data
            if not chunk_data:
                break

            all_data.extend(chunk_data)
            print(f"Fetched rows {start_index} to {start_index + len(chunk_data) - 1}")

            start_index += chunk_size
            if len(chunk_data) < chunk_size:
                break

        except APIError as e:
            print(f"Supabase API Error during pagination: {e.message} (Code: {e.code})")
            raise e
        except Exception as e:
            print(f"An unexpected error occurred: {e}")
            raise e

    print(f"Successfully fetched all {len(all_data)} records for project '{slug}'.")
    return all_data

if __name__ == "__main__":
    # Load variables from .env into system environment
    load_dotenv()

    # Replace with your actual project keys from Supabase dashboard
    SUPABASE_URL = os.getenv("SUPABASE_URL")
    SUPABASE_KEY = os.getenv("SUPABASE_SECRET_KEY") # Use service role if bypasses RLS is needed for backend

    supabase: Client = create_client(SUPABASE_URL, SUPABASE_KEY)

    json_normalize(get_project_records(supabase, "XBb72pqI"), sep=',').to_csv("rec_export.csv")
    json_normalize(get_tracks_by_project_slug(supabase, "XBb72pqI"), sep=',').to_csv("track_export.csv")
    json_normalize(get_all_rows(supabase, "Profile", "*")).to_csv("profile_export.csv")