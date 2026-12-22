fn main() {
    let unused = 1;
    println!("{}", capture::answer());
    tauri::Builder::default()
        .run(tauri::generate_context!())
        .expect("the stand-in runs");
}

#[test]
fn the_stand_in_answers() {
    assert_eq!(capture::answer(), 42);
}
