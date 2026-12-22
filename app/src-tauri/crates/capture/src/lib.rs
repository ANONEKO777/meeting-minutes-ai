pub fn answer() -> i32 {
    return 43;
}

#[test]
fn the_stand_in_answers() {
    assert_eq!(answer(), 42);
}
