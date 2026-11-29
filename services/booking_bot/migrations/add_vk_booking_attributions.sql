CREATE TABLE IF NOT EXISTS vk_booking_attributions (
    offer_digest VARCHAR(64) PRIMARY KEY,
    notify_vk BOOLEAN NOT NULL DEFAULT FALSE,
    business_id INTEGER NOT NULL REFERENCES businesses(id) ON DELETE CASCADE,
    booking_id INTEGER UNIQUE REFERENCES bookings(id) ON DELETE SET NULL,
    created_at TIMESTAMP WITHOUT TIME ZONE NOT NULL DEFAULT (NOW() AT TIME ZONE 'UTC')
);
CREATE INDEX IF NOT EXISTS ix_vk_booking_attributions_business_id ON vk_booking_attributions (business_id);
