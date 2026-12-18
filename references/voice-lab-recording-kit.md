# Voice Lab recording kit

What the voice owner records so Voice Lab can build their narration voice. Everything here was written for SPLICE87;
read it in your own natural accent and do not imitate anyone. Commands are in `references/voice-lab.md`.

Start with the **quick test**. Record the **recommended session** only after the quick-test auditions show the engine
can carry the voice. The **extended dataset** helps only if a benchmark shows that fine-tuning beats zero-shot
cloning on this voice (`voice_lab.py train` stays refused until an engine supports it on the host).

## Before you record

- **Room:** the quietest, softest room available (a bedroom with curtains and a rug beats a bare office). Turn off
  fans, the fridge hum if you can, notifications and air conditioning. Record 10 seconds of silence at the start of
  every file: it lets Voice Lab measure the room.
- **Microphone:** any decent USB or XLR microphone, 15–20 cm from the mouth, slightly off-axis or behind a pop
  filter. Keep the same microphone, distance and room for the whole session. A phone works for the quick test only.
- **Format:** WAV or AIFF, 48 kHz, 24-bit, mono. No compression, no noise reduction, no EQ, no "voice enhance": Voice
  Lab does only gentle cleanup, and processing baked into the source becomes part of the cloned voice.
- **Level:** speak at the loudest you will narrate; the meter should peak between −12 and −6 dBFS. Never touch 0.
- **Delivery:** natural, not "announcer". Breathe where you would breathe. A stumble is fine: pause, and start the
  sentence again. Drink water; avoid dairy before the session.
- **Files:** one file per passage, named `<language>_<register>_<number>.wav`, for example `en_documentary_01.wav`,
  `es_reflective_02.wav`. The register names are: natural, documentary, reflective, energetic, intimate, dramatic,
  curious.

## Tier 1: quick test (about 2–3 minutes)

Read Q1 and Q2 in English and Q3 and Q4 in Spanish, once each, in your natural voice. They give each language a
documentary reference and a natural one.

**Q1 · en_documentary_01**
> The first photograph of the whole Earth was not taken by a professional photographer. It was taken in December
> 1968 by an astronaut who had been told to photograph the surface of the Moon. He turned the camera around instead.
> The picture changed how millions of people thought about the planet, and nobody had planned it.

**Q2 · en_natural_01**
> Okay, so here's the thing I keep coming back to. I've watched that clip maybe a hundred times, and every single
> time I notice something different. Last week it was the hands. This week it's the silence before the first note.
> I honestly don't know what it'll be next week, and I think that's why I keep watching.

**Q3 · es_documentary_01**
> La primera fotografía de la Tierra completa no la hizo un fotógrafo profesional. La tomó en diciembre de 1968 un
> astronauta al que habían pedido fotografiar la superficie de la Luna. En lugar de eso, giró la cámara. Aquella
> imagen cambió la manera en que millones de personas pensaban en el planeta, y nadie la había planeado.

**Q4 · es_natural_01**
> Bueno, te cuento lo que no me puedo quitar de la cabeza. He visto ese vídeo unas cien veces y siempre descubro algo
> nuevo. La semana pasada fueron las manos. Esta semana, el silencio justo antes de la primera nota. No sé qué será
> la próxima, y creo que por eso lo sigo mirando.

## Tier 2: recommended session (about 15–20 minutes)

One passage per register and language. Read each **twice**, with a short pause between takes, as two separate
files (`_01` and `_02`). Each passage is roughly 40 seconds. Let the register come from the meaning, not from a
"voice": a reflective read is slower and lower because the thought is slower, not because you act sad.

### English

**en_documentary** · clear, engaged, explaining
> In 1957, a radio engineer in Bell Labs noticed a faint hiss that would not go away. He cleaned the antenna, checked
> every cable, and even removed a pair of pigeons that had nested inside it. The hiss stayed. Years later, two
> physicists down the road worked out what he had been hearing: the leftover glow of the early universe, about 2.7
> degrees above absolute zero, arriving from every direction at once.

**en_reflective** · slower, inward, thinking while speaking
> I used to think memory worked like a recording. You press play and the moment comes back exactly as it was. It
> doesn't. Every time I remember my grandfather's kitchen, something has moved. The radio is on a different shelf.
> The light is warmer than it could have been. Maybe that's not a failure. Maybe remembering is just another way of
> making something.

**en_energetic** · forward, quick, bright
> And then it happens. The drums drop out, the bass slides under everything, and for four bars the whole room holds
> its breath. Then the kick comes back and two thousand people jump at exactly the same moment. Nobody told them to.
> Nobody counted them in. That's the trick: a good record doesn't ask you to move. It makes standing still the
> harder choice.

**en_intimate** · close to the microphone, quiet, unhurried
> Come a little closer. You don't need to look at the screen for this part. Just listen. Somewhere under the strings
> there's a second voice, very quiet, almost hidden. It only sings four words. Once you've heard it, you can't stop
> hearing it. I think it was put there for whoever was paying enough attention to find it.

**en_dramatic** · weight, contrast, room for silence
> They had one night. One take. No second chance and no safety net. The tape started rolling at eleven minutes past
> two in the morning. And for the next nine minutes... nothing went wrong. Not one note. When it ended, nobody in the
> room said a word. Somebody finally reached over and stopped the tape. Then everyone started to cry.

**en_curious** · questions that are really asked, rising lines
> Why does a minor chord sound sad? Is it something in the physics of the sound, or something we learned as
> children? If you play it to someone who grew up with completely different music, do they hear the same thing? And
> if they don't... what exactly are we hearing when we say a song made us feel something?

**en_natural** · conversational, the way you talk to a friend
> I'll be honest, I almost didn't make this video. I had the idea about two years ago, wrote three pages, and then
> left them in a drawer because I wasn't sure anyone else would care. Then a friend asked me about it over dinner and
> I talked for forty minutes straight. So, here we are. Let's see if I can do it in less than forty.

### Spanish

**es_documentary** · claro, implicado, explicando
> En 1957, un ingeniero de radio notó un siseo débil que no desaparecía. Limpió la antena, revisó cada cable y hasta
> sacó a un par de palomas que habían anidado dentro. El siseo siguió ahí. Años después, dos físicos descubrieron qué
> había estado escuchando: el resplandor que quedó del universo primitivo, a unos 2,7 grados sobre el cero absoluto,
> llegando desde todas las direcciones a la vez.

**es_reflective** · más lento, hacia dentro
> Antes creía que la memoria funcionaba como una grabación. Le das al botón y el momento vuelve tal como fue. No es
> así. Cada vez que recuerdo la cocina de mi abuelo, algo ha cambiado de sitio. La radio está en otra estantería. La
> luz es más cálida de lo que pudo ser. A lo mejor eso no es un fallo. A lo mejor recordar es otra forma de crear.

**es_energetic** · hacia delante, rápido, luminoso
> Y entonces pasa. La batería desaparece, el bajo se desliza por debajo de todo y durante cuatro compases la sala
> entera contiene la respiración. Vuelve el bombo y dos mil personas saltan exactamente a la vez. Nadie se lo pidió.
> Nadie contó hasta tres. Ese es el truco: un buen disco no te pide que te muevas. Hace que quedarte quieto sea lo
> difícil.

**es_intimate** · cerca del micrófono, en voz baja
> Acércate un poco. Para esta parte no hace falta mirar la pantalla. Solo escucha. Debajo de las cuerdas hay una
> segunda voz, muy bajita, casi escondida. Solo canta cuatro palabras. Cuando la oyes una vez, ya no puedes dejar de
> oírla. Creo que la pusieron ahí para quien prestara la atención suficiente.

**es_dramatic** · peso, contraste, silencios
> Tenían una noche. Una toma. Ni segunda oportunidad ni red de seguridad. La cinta empezó a girar a las dos y once de
> la madrugada. Y durante los nueve minutos siguientes... no falló nada. Ni una nota. Cuando terminó, nadie dijo una
> palabra. Al final alguien estiró el brazo y paró la cinta. Y entonces todos se echaron a llorar.

**es_curious** · preguntas de verdad
> ¿Por qué un acorde menor suena triste? ¿Está en la física del sonido o lo aprendimos de niños? Si se lo pones a
> alguien que creció con una música completamente distinta, ¿oye lo mismo? Y si no lo oye... ¿qué estamos escuchando
> exactamente cuando decimos que una canción nos hizo sentir algo?

**es_natural** · como hablas con un amigo
> Te soy sincero, casi no hago este vídeo. Tuve la idea hace dos años, escribí tres páginas y las dejé en un cajón
> porque no sabía si a alguien más le iba a importar. Luego un amigo me preguntó por el tema en una cena y estuve
> hablando cuarenta minutos seguidos. Así que aquí estamos. A ver si esta vez lo cuento en menos de cuarenta.

### Pronunciation passages (both languages, once each)

**en_documentary_names** · names and terms of the kind you will say on screen
> Giorgio Moroder, Nile Rodgers, Hayao Miyazaki, Agnès Varda, Ryuichi Sakamoto, Björk, Chimamanda Ngozi Adichie.
> Vocoder, talk box, sidechain compression, arpeggiator, Roland TR-909, cinéma vérité, mise-en-scène, leitmotif.
> Kyoto, Reykjavík, Guadalajara, Lisbon, Versailles, Montmartre, Worcestershire, Edinburgh.

Add a production's own names to its pronunciation lexicon (`references/voice-lab.md`, Pronunciation) rather than
to this kit.

**es_documentary_nombres** · erres, eñes, diptongos y extranjerismos
> El perro de San Roque no tiene rabo porque Ramón Rodríguez se lo ha robado. Año, niño, sueño, montaña, cigüeña,
> pingüino. Llueve, yo llamo, la llave. Jorge, gente, jirafa, guitarra. Cielo, zapato, cerveza. Sintetizador, vocoder, caja de
> ritmos, Versalles, Montmartre, Reikiavik, Guadalajara, Xochimilco.

## Tier 3: extended dataset (45–60 minutes, only when a benchmark justifies it)

Long, varied, natural speech in your own words. Unscripted speech carries more of your real rhythm than any reading.

1. **Talk, don't read (about 30 minutes, both languages):** three minutes per prompt, one file per prompt, register
   `natural`. Prompts: a film you loved as a teenager and why; a place you have lived and what it sounded like; how
   you would explain your job to a child; an argument you changed your mind about; a piece of music you could not
   stop playing; a trip that went wrong; what you would put in a time capsule; a person who taught you something
   without meaning to; the best meal you remember; something you want to make next.
2. **Long-form reading (about 20 minutes):** read your own writing (essay drafts, notes, past scripts) as if
   narrating a film, split into files of 2–4 minutes, register `documentary` or `reflective` as fits.
3. **Re-read Tier 2 on a different day** (about 10 minutes) with the same setup: consistency across days is what a
   recurring narrator needs.

Keep the extended dataset private. Voice Lab stores it in the voice library on the production drive and archives it
to the archive drive; it is never committed, uploaded or shared.
