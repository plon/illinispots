CREATE TABLE public.course_explorer_load_batches (
    load_id uuid NOT NULL,
    dataset text NOT NULL CHECK (dataset IN ('buildings', 'rooms', 'class_schedule', 'academic_terms')),
    batch_number integer NOT NULL CHECK (batch_number >= 0),
    payload jsonb NOT NULL CHECK (jsonb_typeof(payload) = 'array'),
    staged_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (load_id, dataset, batch_number)
);

ALTER TABLE public.course_explorer_load_batches ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON TABLE public.course_explorer_load_batches FROM PUBLIC, anon, authenticated;
GRANT SELECT, INSERT, DELETE ON TABLE public.course_explorer_load_batches TO service_role;

CREATE FUNCTION public.publish_course_explorer_snapshot(p_load_id uuid, p_expected_counts jsonb)
RETURNS jsonb
LANGUAGE plpgsql
SET search_path = pg_catalog, public
AS $$
DECLARE
    staged_counts jsonb;
    affected_count bigint;
    schedule_count bigint;
    term_count bigint;
    database_counts jsonb;
BEGIN
    -- Freeze the upload and serialize publishers while readers keep using the live tables.
    LOCK TABLE public.course_explorer_load_batches IN SHARE ROW EXCLUSIVE MODE;

    SELECT jsonb_object_agg(counts.dataset, counts.row_count)
    INTO staged_counts
    FROM (
        SELECT datasets.name AS dataset, COALESCE(sum(jsonb_array_length(batch.payload)), 0) AS row_count
        FROM unnest(ARRAY['buildings', 'rooms', 'class_schedule', 'academic_terms']) AS datasets(name)
        LEFT JOIN public.course_explorer_load_batches AS batch
            ON batch.load_id = p_load_id AND batch.dataset = datasets.name
        GROUP BY datasets.name
    ) AS counts;

    IF staged_counts IS DISTINCT FROM p_expected_counts
        OR (staged_counts->>'buildings')::bigint = 0
        OR (staged_counts->>'rooms')::bigint = 0
        OR (staged_counts->>'class_schedule')::bigint = 0
    THEN
        RAISE EXCEPTION 'Incomplete Course Explorer snapshot. Expected %, staged %',
            p_expected_counts, staged_counts;
    END IF;

    LOCK TABLE public.buildings, public.rooms, public.academic_terms, public.class_schedule
        IN SHARE ROW EXCLUSIVE MODE;

    INSERT INTO public.buildings (
        name, latitude, longitude,
        monday_open, monday_close, tuesday_open, tuesday_close,
        wednesday_open, wednesday_close, thursday_open, thursday_close,
        friday_open, friday_close, saturday_open, saturday_close,
        sunday_open, sunday_close
    )
    SELECT building.name, building.latitude, building.longitude,
        building.monday_open, building.monday_close, building.tuesday_open, building.tuesday_close,
        building.wednesday_open, building.wednesday_close, building.thursday_open, building.thursday_close,
        building.friday_open, building.friday_close, building.saturday_open, building.saturday_close,
        building.sunday_open, building.sunday_close
    FROM public.course_explorer_load_batches AS batch
    CROSS JOIN LATERAL jsonb_populate_recordset(NULL::public.buildings, batch.payload) AS building
    WHERE batch.load_id = p_load_id AND batch.dataset = 'buildings'
    ON CONFLICT (name) DO UPDATE SET
        latitude = EXCLUDED.latitude,
        longitude = EXCLUDED.longitude,
        monday_open = EXCLUDED.monday_open,
        monday_close = EXCLUDED.monday_close,
        tuesday_open = EXCLUDED.tuesday_open,
        tuesday_close = EXCLUDED.tuesday_close,
        wednesday_open = EXCLUDED.wednesday_open,
        wednesday_close = EXCLUDED.wednesday_close,
        thursday_open = EXCLUDED.thursday_open,
        thursday_close = EXCLUDED.thursday_close,
        friday_open = EXCLUDED.friday_open,
        friday_close = EXCLUDED.friday_close,
        saturday_open = EXCLUDED.saturday_open,
        saturday_close = EXCLUDED.saturday_close,
        sunday_open = EXCLUDED.sunday_open,
        sunday_close = EXCLUDED.sunday_close;
    GET DIAGNOSTICS affected_count = ROW_COUNT;
    IF affected_count <> (p_expected_counts->>'buildings')::bigint THEN
        RAISE EXCEPTION 'Course Explorer building upsert count mismatch';
    END IF;

    INSERT INTO public.rooms (building_name, room_number)
    SELECT room.building_name, room.room_number
    FROM public.course_explorer_load_batches AS batch
    CROSS JOIN LATERAL jsonb_populate_recordset(NULL::public.rooms, batch.payload) AS room
    WHERE batch.load_id = p_load_id AND batch.dataset = 'rooms'
    ON CONFLICT (building_name, room_number) DO UPDATE SET room_number = EXCLUDED.room_number;
    GET DIAGNOSTICS affected_count = ROW_COUNT;
    IF affected_count <> (p_expected_counts->>'rooms')::bigint THEN
        RAISE EXCEPTION 'Course Explorer room upsert count mismatch';
    END IF;

    DELETE FROM public.academic_terms;
    INSERT INTO public.academic_terms (academic_year, term, part_of_term, start_date, end_date)
    SELECT term.academic_year, term.term, term.part_of_term, term.start_date, term.end_date
    FROM public.course_explorer_load_batches AS batch
    CROSS JOIN LATERAL jsonb_populate_recordset(NULL::public.academic_terms, batch.payload) AS term
    WHERE batch.load_id = p_load_id AND batch.dataset = 'academic_terms';

    DELETE FROM public.class_schedule;
    INSERT INTO public.class_schedule (
        building_name, room_number, course_code, course_title,
        start_time, end_time, day_of_week, start_date, end_date
    )
    SELECT schedule.building_name, schedule.room_number, schedule.course_code, schedule.course_title,
        schedule.start_time, schedule.end_time, schedule.day_of_week, schedule.start_date, schedule.end_date
    FROM public.course_explorer_load_batches AS batch
    CROSS JOIN LATERAL jsonb_populate_recordset(NULL::public.class_schedule, batch.payload) AS schedule
    WHERE batch.load_id = p_load_id AND batch.dataset = 'class_schedule';

    SELECT count(*) INTO schedule_count FROM public.class_schedule;
    SELECT count(*) INTO term_count FROM public.academic_terms;
    IF schedule_count <> (p_expected_counts->>'class_schedule')::bigint
        OR term_count <> (p_expected_counts->>'academic_terms')::bigint
    THEN
        RAISE EXCEPTION 'Published Course Explorer schedule or academic term count mismatch';
    END IF;

    SELECT jsonb_build_object(
        'buildings', (SELECT count(*) FROM public.buildings),
        'rooms', (SELECT count(*) FROM public.rooms),
        'class_schedule_rows', schedule_count,
        'academic_terms', term_count
    ) INTO database_counts;

    DELETE FROM public.course_explorer_load_batches
    WHERE load_id = p_load_id OR staged_at < now() - interval '1 day';
    RETURN database_counts;
END;
$$;

REVOKE EXECUTE ON FUNCTION public.publish_course_explorer_snapshot(uuid, jsonb)
    FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.publish_course_explorer_snapshot(uuid, jsonb) TO service_role;
