import os
import random
import time
from collections import Counter
from datetime import datetime
from io import StringIO
from zoneinfo import ZoneInfo
from dotenv import load_dotenv, find_dotenv
from supabase.client import create_client
import pandas as pd
from curl_cffi import requests
from job_summary import markdown_table, write_summary
from utils.buildingnames import alias_map
from sentry_monitor import emit_gauges


TABLEAU_CSV_URL = "https://tableau.admin.uillinois.edu/views/DailyEventSummary/DailyEvents.csv"
TABLEAU_REQUEST_ATTEMPTS = 10
TABLEAU_REQUEST_TIMEOUT = 60
TABLEAU_RETRY_BACKOFF_SECONDS = 5
TABLEAU_RETRY_MAX_BACKOFF_SECONDS = 240


def record_skip(skips, row, reason):
    building = row["building_name"]
    source = row.get("source_building", building)
    room = row["room_number"]
    building_label = "—" if pd.isna(building) else str(building)
    source_label = "—" if pd.isna(source) else str(source)
    location = (
        building_label,
        source_label if source_label != building_label else "—",
        "—" if pd.isna(room) else str(room),
    )
    skips[(*location, reason)] += 1


def timestamp_issue(start_time, end_time):
    if pd.isna(start_time) and pd.isna(end_time):
        return "Invalid start and end timestamps"
    if pd.isna(start_time):
        return "Invalid start timestamp"
    return "Invalid end timestamp"


def write_github_summary(events, load_counts, load_skips, status) -> None:
    run_date = datetime.now(ZoneInfo("America/Chicago")).date().isoformat()
    markdown = f"\n## Tableau daily events\n\n**Run date (Central):** {run_date}\n\n{status}\n"
    if events is None:
        write_summary("tableau", markdown)
        return

    skipped = events.attrs.get("timestamp_skips", Counter()) + load_skips
    markdown += "\n" + markdown_table(
        ("Metric", "Count"),
        (
            ("Tableau source rows", events.attrs.get("tableau_rows", len(events))),
            ("Valid timestamp rows", len(events)),
            ("Inserted daily events", load_counts["inserted_events"] if load_counts else "—"),
            ("Invalid timestamps", events.attrs.get("invalid_timestamp_events", 0)),
            ("Rejected during load validation", sum(load_skips.values()) if load_counts or load_skips else "—"),
            ("Total skipped" if load_counts else "Skips identified before failure", sum(skipped.values())),
        ),
    )
    if skipped:
        by_reason = Counter()
        for (*_, reason), count in skipped.items():
            by_reason[reason] += count
        markdown += "\n### Events skipped by reason\n\n"
        markdown += markdown_table(("Reason", "Events skipped"), by_reason.most_common())
        markdown += "\n### Events skipped by location\n\n"
        markdown += markdown_table(
            ("Building", "Tableau building name if different", "Room", "Reason", "Events skipped"),
            ((*key, count) for key, count in sorted(skipped.items(), key=lambda item: (-item[1], item[0]))),
        )
    write_summary("tableau", markdown)


def get_supabase_client():
    """Initialize and return Supabase client.

    Returns:
        Client: Supabase client instance.
        
    Raises:
        ValueError: If Supabase URL or Key are not set.
    """
    load_dotenv(find_dotenv('.env.local'))
    
    supabase_url = os.getenv("SUPABASE_URL")
    supabase_key = os.getenv("SUPABASE_SECRET_KEY")
    
    if not supabase_url or not supabase_key:
        raise ValueError("Supabase URL and SUPABASE_SECRET_KEY must be set in .env.local")
    return create_client(supabase_url, supabase_key)


def get_events_df():
    """Fetch events data from a Tableau dashboard and processes it into a pandas DataFrame.

    Returns:
        DataFrame: Pandas DataFrame representing all events found in the Tableau
            dashboard with these columns: start_time, end_time, building, customer,
            customer_contact, event_name, room.
    """

    previous_response_was_empty = False
    for attempt in range(1, TABLEAU_REQUEST_ATTEMPTS + 1):
        try:
            response = requests.get(
                TABLEAU_CSV_URL,
                impersonate="chrome",
                timeout=TABLEAU_REQUEST_TIMEOUT,
            )
            response.raise_for_status()
            csv_data = response.text
        except requests.exceptions.RequestException as exc:
            previous_response_was_empty = False
            if attempt == TABLEAU_REQUEST_ATTEMPTS:
                raise RuntimeError(
                    f"Unable to fetch Tableau daily events after "
                    f"{TABLEAU_REQUEST_ATTEMPTS} attempts"
                ) from exc

            retry_reason = f"Tableau request failed: {exc}"
        else:
            content_type = response.headers.get("Content-Type", "").split(";", 1)[0].strip().lower()
            is_empty_csv = (
                response.status_code == 200 and content_type == "text/csv" and csv_data == "\r\n"
            )
            if not is_empty_csv:
                break
            if previous_response_was_empty:
                print("Tableau returned two consecutive zero-event CSV responses")
                return pd.DataFrame(
                    columns=["start_time", "end_time", "building_name", "occupant", "event_name", "room_number"]
                )
            if attempt == TABLEAU_REQUEST_ATTEMPTS:
                raise RuntimeError("Unable to confirm Tableau's zero-event CSV snapshot")
            previous_response_was_empty = True
            retry_reason = "Tableau returned an empty CSV that needs confirmation"

        delay = min(
            TABLEAU_RETRY_BACKOFF_SECONDS * (2 ** (attempt - 1)),
            TABLEAU_RETRY_MAX_BACKOFF_SECONDS,
        )
        sleep_for = random.uniform(delay / 2, delay)
        print(
            f"{retry_reason} (attempt {attempt}/{TABLEAU_REQUEST_ATTEMPTS}). "
            f"Retrying in {sleep_for:.0f} seconds"
        )
        time.sleep(sleep_for)

    print("Fetched data from Tableau")
    df = pd.read_csv(StringIO(csv_data))

    # Fix EndTime column, delete old one
    df["end_time"] = pd.to_datetime(
        df["EndTime"],
        format="%m/%d/%Y %I:%M:%S %p",
        errors='coerce'  # Convert invalid dates to NaT
    ).dt.tz_localize("America/Chicago", ambiguous='infer')
    df = df.drop("EndTime", axis=1)
    df = df.drop("Measure Values", axis=1)
    df = df.drop("Open/Close", axis=1)
    df = df.drop("CustomerContact", axis=1)
    df = df.drop("Measure Names", axis=1)
    
    # Create the 'start_time' attribute by combining 'StartDate' and 'StartTime'
    df["start_time"] = pd.to_datetime(
        df["StartDate"].astype(str) + " " + df["StartTime"].map(lambda s: s.split(" ", 1)[1] if isinstance(s, str) and " " in s else s),
        format="%m/%d/%Y %I:%M:%S %p",
        errors='coerce'  # Convert invalid dates to NaT
    ).dt.tz_localize("America/Chicago", ambiguous='infer')

    df = df.drop(columns=["StartDate", "StartTime"])

    df = df.rename(
        columns={
            "Building": "building_name",
            "Customer": "occupant",
            # "CustomerContact": "customer_contact",
            "EventName": "event_name",
            "Room": "room_number",
        }
    )

    # Normalize building names using alias map
    df["source_building"] = df["building_name"]
    df["building_name"] = df["building_name"].map(
        lambda name: alias_map.get(str(name), str(name)), na_action="ignore"
    )

    initial_count = len(df)
    invalid_timestamps = df["start_time"].isna() | df["end_time"].isna()
    timestamp_skips = Counter()
    for _, row in df.loc[invalid_timestamps].iterrows():
        record_skip(timestamp_skips, row, timestamp_issue(row["start_time"], row["end_time"]))
    df = df.loc[~invalid_timestamps].copy()
    dropped_count = initial_count - len(df)
    if dropped_count:
        print(f"Dropped {dropped_count} rows with invalid timestamps")
    df.attrs["tableau_rows"] = initial_count
    df.attrs["invalid_timestamp_events"] = dropped_count
    df.attrs["timestamp_skips"] = timestamp_skips

    print("Finished processing data")

    return df


def load_to_postgres(df, load_skips=None):
    """Loads the events data into a PostgreSQL database.

    Args:
        df (DataFrame): Pandas DataFrame containing events data.
        load_skips (Counter): Optional counts by building, room and rejection reason.

    Returns:
        dict | bool: Inserted and unloadable event counts, or False when the
            database insert itself failed. An empty validated snapshot is
            success with zero inserted events so stale events are cleared.
    """
    supabase = get_supabase_client()

    # Get valid rooms from the database
    result = supabase.table('rooms').select('building_name,room_number').execute()
    valid_rooms = {(room['building_name'], room['room_number']) for room in result.data}

    events_to_insert = []
    if load_skips is None:
        load_skips = Counter()

    for _, row in df.iterrows():
        building_name = row['building_name']
        room_number = row['room_number']
        event_name = row['event_name']
        start_time = row['start_time']
        end_time = row['end_time']
        occupant = row['occupant']
        
        # Check for missing or invalid data
        if pd.isna(start_time) or pd.isna(end_time):
            record_skip(load_skips, row, timestamp_issue(start_time, end_time))
            continue

        missing_fields = [
            label for label, value in (
                ("building", building_name), ("room number", room_number), ("event name", event_name)
            ) if pd.isna(value)
        ]
        if missing_fields:
            record_skip(load_skips, row, f"Missing {', '.join(missing_fields)}")
            continue
        
        # Check if room exists in database
        if (building_name, room_number) not in valid_rooms:
            print(f"Skipping room not in database: {building_name} - {room_number}")
            record_skip(load_skips, row, "Building and room pair missing from Supabase")
            continue
        
        # Convert pandas timestamps to ISO format strings for Supabase
        try:
            start_time_str = start_time.isoformat()
            end_time_str = end_time.isoformat()
        except (ValueError, AttributeError):
            record_skip(load_skips, row, "Timestamp conversion error")
            continue
        
        events_to_insert.append({
            'building_name': str(building_name),
            'room_number': str(room_number),
            'event_name': str(event_name),
            'start_time': start_time_str,
            'end_time': end_time_str,
            'occupant': str(occupant) if pd.notna(occupant) else ''
        })

    unloadable_events = sum(load_skips.values())
    if unloadable_events:
        print(f"Skipped {unloadable_events} invalid events")

    try:
        supabase.table('daily_events').delete().gte('id', 0).execute()
        print("Cleared existing events")
    except Exception as e:
        print(f"Error clearing existing events: {str(e)}")
        raise

    # Insert events in batches
    if events_to_insert:
        try:
            supabase.table('daily_events').insert(events_to_insert).execute()
            print(f"Successfully inserted {len(events_to_insert)} events")
            return {
                "inserted_events": len(events_to_insert),
                "unloadable_events": unloadable_events,
            }
        except Exception as e:
            print(f"Error inserting events: {str(e)}")
            return False
    else:
        print("No valid events to insert; cleared snapshot remains empty")
        return {
            "inserted_events": 0,
            "unloadable_events": unloadable_events,
        }

def main():
    events = None
    load_counts = None
    load_skips = Counter()
    status = "**Failed stage:** Fetch and parse Tableau snapshot."
    try:
        print("Step 1: Process data from Tableau dashboard")
        events = get_events_df()

        status = "**Failed stage:** Load daily events into Supabase."
        print("Step 2: Load data to PostgreSQL")
        load_counts = load_to_postgres(events, load_skips)
        if load_counts is False:
            raise RuntimeError("Failed Step 2: Error inserting events")

        status = "**Supabase load complete. Failed stage:** Refresh room availability cache."
        print("Step 3: Refresh Room Availability Cache")
        supabase = get_supabase_client()
        supabase.rpc('refresh_room_availability_cache', {}).execute()
        print("Finished Step 3: Cache refreshed")
        status = "**Supabase load complete. Availability cache refreshed.**"
    finally:
        write_github_summary(events, load_counts, load_skips, status)

    invalid_timestamp_events = events.attrs.get("invalid_timestamp_events", 0)
    unloadable_events = load_counts["unloadable_events"]
    tableau_rows = events.attrs.get("tableau_rows", len(events))
    valid_rows = len(events)
    inserted_events = load_counts["inserted_events"]
    skipped_events = invalid_timestamp_events + unloadable_events
    emit_gauges(
        {
            "pipeline.data.tableau_rows": tableau_rows,
            "pipeline.data.valid_timestamp_events": valid_rows,
            "pipeline.database.daily_events": inserted_events,
            "pipeline.data.invalid_timestamp_events": invalid_timestamp_events,
            "pipeline.data.unloadable_events": unloadable_events,
            "pipeline.data.skipped_events": skipped_events,
        },
        {"pipeline": "tableau-daily-events"},
    )

    print("Job complete!")

    return "Updated data"


if __name__ == "__main__":
    main()
