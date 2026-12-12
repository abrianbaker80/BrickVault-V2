-- Notes belong to a receipt, not to a catalog item or a bin. Every transfer
-- and physical return keeps the original placement's delivery lineage.
ALTER TABLE brickvault.deliveries
    ADD COLUMN figure_grade text,
    ADD COLUMN buyer_note text,
    ADD COLUMN private_note text,
    ADD CONSTRAINT stock_notes_shape CHECK (
        (num_nonnulls(figure_grade,buyer_note,private_note)=0 OR catalog_id IS NOT NULL)
        AND (buyer_note IS NULL OR (length(buyer_note) BETWEEN 1 AND 512
            AND btrim(buyer_note,E' \n')=buyer_note AND replace(buyer_note,E'\n','') !~ '[[:cntrl:]]'))
        AND (private_note IS NULL OR (length(private_note) BETWEEN 1 AND 512
            AND btrim(private_note,E' \n')=private_note AND replace(private_note,E'\n','') !~ '[[:cntrl:]]')));

CREATE FUNCTION brickvault.guard_stock_notes() RETURNS trigger LANGUAGE plpgsql
    SET search_path=pg_catalog AS $$
DECLARE
    kind text;
    state text;
BEGIN
    SELECT item_type,condition INTO kind,state FROM brickvault.catalog WHERE id=NEW.catalog_id FOR SHARE;
    IF NEW.figure_grade IS NOT NULL AND (kind IS DISTINCT FROM 'minifigure' OR NOT (
        (state='new' AND NEW.figure_grade IN ('New: Never Assembled','New: Assembled')) OR
        (state='used' AND NEW.figure_grade IN ('Used: Excellent','Used: Good','Used: Fair','Used: Poor')))) THEN
        RAISE check_violation USING CONSTRAINT='stock_grade_mismatch';
    END IF;
    IF kind='minifigure' AND NEW.buyer_note ~ '^(New: (Never Assembled|Assembled)|Used: (Excellent|Good|Fair|Poor))($| - )' THEN
        RAISE check_violation USING CONSTRAINT='stock_grade_mismatch';
    END IF;
    RETURN NEW;
END;
$$;
CREATE TRIGGER check_stock_notes BEFORE INSERT ON brickvault.deliveries
    FOR EACH ROW WHEN (NEW.figure_grade IS NOT NULL OR NEW.buyer_note IS NOT NULL)
    EXECUTE FUNCTION brickvault.guard_stock_notes();
REVOKE ALL ON FUNCTION brickvault.guard_stock_notes() FROM PUBLIC;

-- An offer retains the buyer's description even after all its backing is
-- withdrawn. Neither its identity nor its listing includes private notes.
ALTER TABLE brickvault.offers ADD COLUMN buyer_description text;
CREATE FUNCTION brickvault.position_buyer_description(position_id uuid)
RETURNS text LANGUAGE sql STABLE SET search_path=pg_catalog AS $$
    SELECT NULLIF(concat_ws(' - ',d.figure_grade,d.buyer_note),'')
    FROM brickvault.placement_positions p
    JOIN brickvault.placements original ON original.id=p.origin_placement_id
    JOIN brickvault.deliveries d ON d.id=original.delivery_id
    WHERE p.id=position_id
$$;
REVOKE ALL ON FUNCTION brickvault.position_buyer_description(uuid) FROM PUBLIC;

CREATE FUNCTION brickvault.guard_offer_description() RETURNS trigger LANGUAGE plpgsql
    SET search_path=pg_catalog AS $$
BEGIN
    IF (SELECT buyer_description FROM brickvault.offers WHERE id=NEW.offer_id)
        IS DISTINCT FROM brickvault.position_buyer_description(NEW.placement_id) THEN
        RAISE check_violation USING CONSTRAINT='stock_description_mismatch';
    END IF;
    RETURN NEW;
END;
$$;
CREATE TRIGGER verify_offer_description BEFORE INSERT ON brickvault.offer_backing
    FOR EACH ROW EXECUTE FUNCTION brickvault.guard_offer_description();
REVOKE ALL ON FUNCTION brickvault.guard_offer_description() FROM PUBLIC;

-- Use the existing worker authorization filter. Never grant direct access to
-- the delivery notes or unrelated listing descriptions to a worker.
CREATE FUNCTION brickvault.read_offer_with_description(p_offers uuid[])
RETURNS TABLE(id uuid,purchase_id uuid,catalog_id uuid,catalog_revision integer,item_number text,item_type text,
    condition text,color_state text,color_id integer,completeness text,currency text,unit_price_minor integer,
    set_contents smallint,integration_eligible boolean,current_revision boolean,confirmed_origin boolean,
    variant text,price_scale_verified boolean,buyer_description text)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog AS $$
    SELECT e.*,o.buyer_description FROM brickvault.read_offer_evidence(p_offers) e
    JOIN brickvault.offers o ON o.id=e.id
$$;
REVOKE ALL ON FUNCTION brickvault.read_offer_with_description(uuid[]) FROM PUBLIC;
