from supabase import Client
from postgrest.exceptions import APIError

def get_all_rows(client: Client, table_name: str, columns: str ='*'):
    """
    Fetches all rows from a Supabase table, automatically paginating 
    in chunks of 1,000 rows until the entire table is retrieved.
    """
    all_data = []
    chunk_size = 1000
    start_index = 0
    
    print(f"Starting bulk fetch from table: '{table_name}'...")
    
    while True:
        end_index = start_index + chunk_size - 1
        
        try:
            # Request a specific slice of rows (e.g., 0-999, 1000-1999)
            response = (
                client.table(table_name)
                .select(columns)
                .range(start_index, end_index)
                .execute()
            )
            
            chunk_data = response.data
            
            # If no data is returned, we've hit the end of the table
            if not chunk_data:
                break
                
            all_data.extend(chunk_data)
            print(f"Fetched rows {start_index} to {start_index + len(chunk_data) - 1}")
            
            # Move the window forward for the next loop
            start_index += chunk_size
            
            # If the chunk returned is smaller than 1000, it was the final page
            if len(chunk_data) < chunk_size:
                break
                
        except APIError as e:
            print(f"Supabase API Error during pagination: {e.message} (Code: {e.code})")
            raise e
        except Exception as e:
            print(f"An unexpected error occurred: {e}")
            raise e
            
    print(f"Successfully fetched all {len(all_data)} rows from '{table_name}'.")
    return all_data

def get_map_ids(client: Client):
    data = []
    try:
        data = get_all_rows(client, "Map", "tmx_id,uid,name,last_updated")
    except APIError as e:
        print(f"{e.code}: {e.message}")
    return data

def get_map_by_uid(client: Client, uid: str) -> dict:
    try:
        response = (
            client.table("Map")
            .select("tmx_id,uid,name,last_updated")
            .eq("uid", uid)
            .execute()
        )   
    except APIError as e:
        print(f"Supabase API Error: {e.message} (Code: {e.code})")
        raise e
    except Exception as e:
        print(f"An unexpected error occurred: {e}")
        raise e
            
    return response.data[0]

def get_all_identities(client: Client):
    data = []
    try:
        data = get_all_rows(client, "PlayerIdentity", "provider,external_id,username")
    except APIError as e:
        print(f"{e.code}: {e.message}")
    return data

def dedupe_records(data: list[dict]) -> list[dict]:
    """
    Keeps one record per (map_uid, player_identity_id, leaderboard): the fastest,
    then the earliest driven. Dedimania can list the same login twice on a map, and
    Postgres rejects an upsert batch that hits the same key twice (error 21000).
    """
    best = {}
    for rec in data:
        key = (rec["map_uid"], str(rec["player_identity_id"]), rec["leaderboard"])
        current = best.get(key)
        if current is None or (rec["time"], rec["driven_on"]) < (current["time"], current["driven_on"]):
            best[key] = rec
    return list(best.values())

def dedupe_players(data: list[dict]) -> list[dict]:
    """Keeps the last row per (provider, external_id) so an upsert batch never repeats a key."""
    return list({(p["provider"], str(p["external_id"])): p for p in data}.values())

def upsert_records(client: Client, data: list[dict]):
    try:
        client.table("Record").upsert(dedupe_records(data), on_conflict="map_uid,player_identity_id,leaderboard").execute()
    except APIError as e:
        print(f"{e.code}: {e.message}")

def upsert_players(client: Client, data: list[dict]):
    try:
        client.table("PlayerIdentity").upsert(dedupe_players(data), on_conflict="provider,external_id").execute()
    except APIError as e:
        print(f"{e.code}: {e.message}")

def upsert_maps(client: Client, data: list[dict]):
    try:
        client.table("Map").upsert(data, on_conflict="uid").execute()
    except APIError as e:
        print(f"{e.code}: {e.message}")

def _identity_key(provider, external_id) -> tuple[str, str]:
    # TMX ids are ints in the graph but text in the database; compare as strings
    return (provider, str(external_id))

def _cluster_display_name(cluster: list[tuple[str, str]], id_name_map: dict) -> str:
    # First known username in the cluster, else the raw external id
    for _, external_id in cluster:
        name = id_name_map.get(external_id)
        if name:
            return name
    return str(cluster[0][1])

def sync_connected_components(
    components: list[list[tuple[str, str]]], id_name_map: dict, client: Client,
    chunk_size: int = 1000,
):
    # 1. Every non-empty cluster gets a profile, including single identities
    clusters = [c for c in components if c]
    if not clusters:
        return

    # 2. Look up the existing profile of every identity, in chunks
    all_identities = [
        {"provider": node[0], "external_id": str(node[1])}
        for cluster in clusters
        for node in cluster
    ]
    identity_to_profile = {}
    for i in range(0, len(all_identities), chunk_size):
        response = client.rpc(
            "get_matched_identities", {"identities": all_identities[i:i + chunk_size]}
        ).execute()
        for row in response.data:
            identity_to_profile[_identity_key(row["provider"], row["external_id"])] = row["profile_id"]

    # 3. Resolve the target profile of each cluster
    clusters_needing_profiles = []
    cluster_to_target_profile = {}
    deprecated_to_survivor = {}

    for idx, cluster in enumerate(clusters):
        profile_counts = {}
        for node in cluster:
            pid = identity_to_profile.get(_identity_key(node[0], node[1]))
            if pid is not None:
                profile_counts[pid] = profile_counts.get(pid, 0) + 1

        if not profile_counts:
            clusters_needing_profiles.append((idx, _cluster_display_name(cluster, id_name_map)))
        elif len(profile_counts) == 1:
            cluster_to_target_profile[idx] = next(iter(profile_counts))
        else:
            # Merge: the profile holding the most identities survives (ties by id)
            ranked = sorted(profile_counts, key=lambda pid: (-profile_counts[pid], str(pid)))
            survivor_id = ranked[0]
            cluster_to_target_profile[idx] = survivor_id
            for old_id in ranked[1:]:
                deprecated_to_survivor[old_id] = survivor_id

    # 4. Create the new profiles in batches
    for i in range(0, len(clusters_needing_profiles), chunk_size):
        batch = clusters_needing_profiles[i:i + chunk_size]
        inserted_profiles = client.table("Profile").insert(
            [{"display_name": name, "role": "GUEST"} for _, name in batch]
        ).execute()
        for (idx, _), new_profile in zip(batch, inserted_profiles.data):
            cluster_to_target_profile[idx] = new_profile["id"]

    # 5. Merge: move each deprecated profile's identities to its own cluster's survivor
    for old_id, survivor_id in deprecated_to_survivor.items():
        client.table("MatchedIdentity").update(
            {"profile_id": survivor_id}
        ).eq("profile_id", old_id).execute()
        client.table("Profile").update({"merged_into_id": survivor_id}).eq("id", old_id).execute()

    # 6. Upsert every identity's link to its cluster's profile, in chunks
    all_matched_records = [
        {
            "provider": node[0],
            "external_id": str(node[1]),
            "profile_id": cluster_to_target_profile[idx],
        }
        for idx, cluster in enumerate(clusters)
        for node in cluster
    ]
    for i in range(0, len(all_matched_records), chunk_size):
        client.table("MatchedIdentity").upsert(
            all_matched_records[i:i + chunk_size], on_conflict="provider, external_id, profile_id"
        ).execute()

def get_all_profiles(client: Client):
    data = []
    try:
        data = get_all_rows(client, "Profile", "MatchedIdentity(*)")
    except APIError as e:
        print(f"{e.code}: {e.message}")
    return data