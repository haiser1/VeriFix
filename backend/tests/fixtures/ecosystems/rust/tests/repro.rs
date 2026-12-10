#[test]
fn total_excludes_seeded_off_by_one() {
    assert_eq!(rust_orders::total(100, 2), 200);
}
