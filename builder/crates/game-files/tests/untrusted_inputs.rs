//! Inputs we do not control: a `.nup` (and the ExeFS modules inside it) and a mod's ExeFS patch files. Each test
//! builds its own bytes; none of them needs a real module, a real patch or any file of the game.
//!
//! These are the reproducers for the bounds holes the fuzzing found. They are written to fail on `origin/main`
//! `be663a08a` (`the parser accepts / panics on`) and to pass once the parser refuses with a message.

use game_files::nso::{MAX_MODULE, Nso};
use game_files::patches::Main;

fn w32(v: &mut [u8], at: usize, x: u32) {
    v[at..at + 4].copy_from_slice(&x.to_le_bytes());
}

fn w64(v: &mut [u8], at: usize, x: u64) {
    v[at..at + 8].copy_from_slice(&x.to_le_bytes());
}

/// A minimal module, 0x160 bytes: one `.text` holding MOD0 (at image 0x10), its five fields, a zero dynamic tag
/// terminator at image 0x08 and a dynamic section at image 0x40, plus an `.eh_frame_hdr` at 0x60 when asked.
/// `bss_end` is MOD0's bss end (the number that sizes the image); `dynamic` are (tag, value) pairs written over the
/// terminator; `eh` is (start, end).
fn module(bss_end: u32, dynamic: &[(i64, u64)], eh: Option<(u32, u32, u32)>) -> Vec<u8> {
    let text = 0x90usize;
    let mut raw = vec![0u8; 0x100 + text];
    raw[..4].copy_from_slice(b"NSO0");
    w32(&mut raw, 0x0C, 0); // no compression, no hashes
    w32(&mut raw, 0x10, 0x100); // .text: file offset
    w32(&mut raw, 0x14, 0); // .text: memory offset
    w32(&mut raw, 0x18, text as u32); // .text: size
    w32(&mut raw, 0x20, 0); // .rodata: file offset
    w32(&mut raw, 0x24, text as u32);
    w32(&mut raw, 0x28, 0); // .rodata: empty
    w32(&mut raw, 0x30, 0); // .data: file offset
    w32(&mut raw, 0x34, text as u32);
    w32(&mut raw, 0x38, 0); // .data: empty
    w32(&mut raw, 0x3C, 0); // the header's bss size (not the number that sizes the image)
    w32(&mut raw, 0x60, text as u32); // .text: stored size
    let base = 0x100usize;
    // image: [4] = MOD0's offset; MOD0 at 0x10 and its five fields at 0x14..0x28, each a signed delta from MOD0;
    // the dynamic section at 0x30; the eh frame header at 0x70.
    w32(&mut raw, base + 4, 0x10);
    raw[base + 0x10..base + 0x14].copy_from_slice(b"MOD0");
    let d = |to: i64| ((to - 0x10) as i32) as u32;
    let (eh_s, eh_e) = eh.map_or((0x28, 0x28), |(s, e, _)| (s, e));
    w32(&mut raw, base + 0x14, d(0x30)); // dynamic
    w32(&mut raw, base + 0x18, d(0x38)); // bss start
    w32(&mut raw, base + 0x1C, d(i64::from(bss_end))); // bss end
    w32(&mut raw, base + 0x20, d(i64::from(eh_s))); // eh_frame_hdr start
    w32(&mut raw, base + 0x24, d(i64::from(eh_e))); // eh_frame_hdr end
    if let Some((s, _, count)) = eh {
        // version 1, pcrel sdata4 pointer, udata4 count, datarel sdata4 table at +12
        raw[base + s as usize..base + s as usize + 4].copy_from_slice(&[1, 0x1b, 0x03, 0x3b]);
        w32(&mut raw, base + s as usize + 8, count);
    }
    let mut at = 0x30usize;
    for &(tag, value) in dynamic {
        w64(&mut raw, base + at, tag as u64);
        w64(&mut raw, base + at + 8, value);
        at += 16;
    }
    w64(&mut raw, base + at, 0); // the zero tag that ends the section
    w64(&mut raw, base + at + 8, 0);
    raw
}

/// `DT_STRTAB`, `DT_SYMTAB`, `DT_STRSZ`: the tags the patch reader adds up.
const DT_SYMTAB: i64 = 6;
const DT_STRTAB: i64 = 5;
const DT_STRSZ: i64 = 10;

#[test]
fn a_module_whose_string_table_wraps_does_not_stop_the_build_with_a_panic() {
    // DT_STRTAB and DT_SYMTAB both u64::MAX (so the symbol count is 0: `strtab <= symtab`), and DT_STRSZ 0x10:
    // `patches::Main::new` reads the tables and pushes `(strtab, strtab + strsz)`, which overflows u64. The builder
    // ships with `overflow-checks = true` (`Cargo.toml`, profile.release), so this is a panic in the released
    // builder, from a .nup the player chose and a patch file the mod ships.
    let raw = module(0x40, &[(DT_SYMTAB, u64::MAX), (DT_STRTAB, u64::MAX), (DT_STRSZ, 0x10)], None);
    let nso = Nso::parse("main".into(), &raw).expect("the module parses: a string table it never reads");
    let got = std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| {
        let m = Main::new(&nso);
        // and the tables it built are used: a write at main+0 is classified, not panicked over
        drop(m);
    }));
    assert!(got.is_ok(), "a crafted .nup stopped the build with a panic instead of refusing it");
}

#[test]
fn a_module_whose_bss_end_asks_for_a_gigabyte_is_refused_not_allocated() {
    // 0x160 bytes of file, and MOD0's bss end at MAX_MODULE - 1: the parse sizes the image from that field alone, so
    // it allocates 1 GiB (measured: image.len() == 1073741823). The header's own bss size is bounded against the
    // segments' end; this field, which is the one that sizes the image, is bounded only by MAX_MODULE.
    let raw = module(MAX_MODULE as u32 - 1, &[], None);
    assert!(raw.len() < 0x200, "the reproducer is {} bytes", raw.len());
    match Nso::parse("main".into(), &raw) {
        Ok(n) => panic!(
            "a {} byte module made the parser allocate {} bytes ({:.0}x)",
            raw.len(),
            n.image.len(),
            n.image.len() as f64 / raw.len() as f64
        ),
        Err(e) => assert!(format!("{e}").contains("bss"), "refused for another reason: {e}"),
    }
}

#[test]
fn a_module_whose_eh_frame_table_count_is_maximum_is_bounded_by_more_than_the_image() {
    // `.eh_frame_hdr` declares its table's range (0x70..0x88: room for two entries) and a count of u32::MAX. The
    // parse reads every entry the count names from `s + 12` on with no bound by the declared end, so it walks the
    // whole image: 8 bytes an entry, the image again. The image is 64 MiB: the bss end the module names, with the
    // header's bss size naming the same end (0x400_0000 = the segments' end 0x90 + the bss), so the module is
    // consistent up to the count this test is about.
    let mut raw = module(1 << 26, &[], Some((0x70, 0x88, u32::MAX)));
    w32(&mut raw, 0x3C, (1 << 26) - 0x90);
    match Nso::parse("main".into(), &raw) {
        Ok(n) => {
            let room = (0x88 - 0x70 - 12) / 8;
            assert!(
                n.eh_funcs.len() <= room,
                "{} function offsets from a {} entry table declaring u32::MAX ({:#x} bytes of image)",
                n.eh_funcs.len(),
                room,
                n.image.len()
            );
        }
        Err(e) => assert!(format!("{e}").contains("eh"), "refused for another reason: {e}"),
    }
}
