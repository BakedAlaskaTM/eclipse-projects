from worker.libs import db_api, records_api, utils
from requests import Session, adapters
from supabase import create_client, Client
from dotenv import load_dotenv
from collections import deque
import os

LIST_COUNT = 50
SAMPLE_SIZE = 15

def get_profile_relations(session: Session, relation_graph: dict, user_ids: list[dict]) -> list[dict]:
    tmx_ids = [row["external_id"] for row in user_ids if (row["provider"]=="TMX" and not relation_graph[utils.parse_external_id(row["external_id"], row["provider"])])]

    print(tmx_ids)

    sample_ids = records_api.get_sample_replays(session, tmx_ids, LIST_COUNT, SAMPLE_SIZE)
    print("Getting logins")
    logins = records_api.find_logins(session, sample_ids)
    return logins

def update_relation_graph(client: Client, relation_graph: dict, relations: list[tuple[str, str]]):
    for r in relations:
        tmx = int(r[0])
        login = r[1]
        relation_graph[tmx].add(login)
        if login not in relation_graph.keys():
            relation_graph[login] = {tmx}
        else:
            relation_graph[login].add(tmx)

    flagged_tmx = set()
    for node, edges in relation_graph.items():
        if type(node) == int and any((isinstance(item, int) or any(isinstance(child_item, int) for child_item in relation_graph[item] if child_item != node)) for item in edges):
            flagged_tmx.add(node)

    player_identity_update = [{"provider": "TMX", "external_id": id, "flagged": True} for id in flagged_tmx]
    if player_identity_update:
        db_api.upsert_players(client, player_identity_update)
    return True

def update_profiles(client: Client, session: Session):
    profiles = db_api.get_all_profiles(client)
    user_ids = db_api.get_all_identities(client)
    id_name_map = {int(id["external_id"]) if id["provider"]=="TMX" else id["external_id"]: id["username"] for id in user_ids}
    relation_graph = utils.construct_profile_graph(profiles, user_ids)
    relations = get_profile_relations(session, relation_graph, user_ids)
    update_relation_graph(client, relation_graph, relations)
    update_identities = []
    updated_profiles = []
    while relation_graph:
        queue = deque()
        nodes = set()
        queue.append(list(relation_graph.keys())[0])
        while queue:
            node = queue.popleft()
            if node not in relation_graph.keys():
                continue
            for child in relation_graph[node]:
                queue.append(child)
            nodes.add(("TMX" if type(node) == int else "DEDIMANIA", node))
            update_identities.append({"provider": "TMX" if type(node) == int else "DEDIMANIA", "external_id": node})
            relation_graph.pop(node)
        updated_profiles.append(list(nodes))

    client.table("PlayerIdentity").upsert(update_identities, on_conflict="provider, external_id").execute()
    print("Syncing relations")
    db_api.sync_connected_components(updated_profiles, id_name_map, client)

if __name__ == "__main__":
    # Load variables from .env into system environment
    load_dotenv()

    # Replace with your actual project keys from Supabase dashboard
    SUPABASE_URL = os.getenv("SUPABASE_URL")
    SUPABASE_KEY = os.getenv("SUPABASE_SECRET_KEY") # Use service role if bypasses RLS is needed for backend

    supabase: Client = create_client(SUPABASE_URL, SUPABASE_KEY)
    session = Session()
    adapter = adapters.HTTPAdapter(pool_connections=8, pool_maxsize=8)
    session.mount('https://', adapter)

    map_ids = db_api.get_map_ids(supabase)
    recs = []
    identities = []

    print("TMX")
    tmx_recs, tmx_identities = records_api.update_tmx_recs(session, map_ids)
    recs.extend(tmx_recs)
    identities.extend(tmx_identities)

    print("DEDIMANIA")
    previous_updates = {m["uid"]: m["last_updated"] for m in map_ids}
    dedi_recs, dedi_identities = records_api.update_dedi_recs(session, map_ids)
    recs.extend(dedi_recs)
    identities.extend(dedi_identities)
    session.close()

    db_api.upsert_players(supabase, identities)
    db_api.upsert_records(supabase, recs)
    # Only after the records are saved: update_dedi_recs set last_updated on the maps it fetched
    updated_maps = [m for m in map_ids if m["last_updated"] != previous_updates[m["uid"]]]
    db_api.save_map_last_updated(supabase, updated_maps)

    print("Syncing profiles")
    update_profiles(supabase, session)

    print("Trimming records")
    supabase.rpc("trim_map_records", {}).execute()