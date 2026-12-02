import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.models.relational import Base, DynamicRecord, Form, FormField, Tenant
from app.services import records
from app.services.form_engine import _ensure_physical_form_table

ROWS = [{"part_no": "P-1", "batch": 7}, {"part_no": "P-2", "batch": 70}, {"part_no": "p-1", "batch": 7}]


@pytest.mark.asyncio
@pytest.mark.parametrize("storage", ["dynamic", "physical_table"])
async def test_iter_raw_equals_matches_the_text_form_of_stored_values(tmp_path, storage):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'records.db'}")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    try:
        async with async_sessionmaker(engine, expire_on_commit=False)() as db:
            db.add(Tenant(id=1, name="isolated", slug="isolated"))
            form = Form(
                id=1, tenant_id=1, name="Parts", code="parts", status="published", storage_mode=storage,
                table_name="isolated_parts" if storage == "physical_table" else None,
            )
            fields = [
                FormField(tenant_id=1, form_id=1, field_name="part_no", label="编号", field_type="string"),
                FormField(tenant_id=1, form_id=1, field_name="batch", label="批次", field_type="integer"),
            ]
            db.add(form)
            db.add_all(fields)
            await db.commit()
            if storage == "physical_table":
                await _ensure_physical_form_table(db, form, fields)
                for row in ROWS:
                    await db.execute(text("INSERT INTO isolated_parts (tenant_id, part_no, batch) VALUES (1, :part_no, :batch)"), row)
            else:
                db.add_all(DynamicRecord(tenant_id=1, form_id=1, data=row) for row in ROWS)
            await db.commit()

            async def part_numbers(equals):
                return [raw["data"]["part_no"] async for raw in records.iter_raw(db, form, fields=fields, equals=equals)]

            assert await part_numbers(("part_no", "P-1")) == ["P-1"]
            assert await part_numbers(("batch", "7")) == ["P-1", "p-1"]
            assert await part_numbers(("batch", "70")) == ["P-2"]
            assert await part_numbers(("part_no", "P-3")) == []
            assert await part_numbers(None) == ["P-1", "P-2", "p-1"]
    finally:
        await engine.dispose()
