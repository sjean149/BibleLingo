import { useEffect, useMemo, useRef, useState } from 'react';
import { Image, Pressable, Text, View, StyleSheet, useWindowDimensions } from 'react-native';
import SpeakerButton, { speak } from '../SpeakerButton';
import { colors, fonts, radius } from '../../theme';
import { shuffle } from '../../utils/text';

// Picture cards: the space under the grid that belongs to the lesson's Check / Continue bar
// (its padding plus the button, and room for the "Correct" line above it), and what each card
// adds around its picture (padding, the word under it, the gaps).
const FOOTER_SPACE = 150;
const CARD_EXTRA = 42; // card padding 6+6, border 2+2, gap 4, the word 20, its padding 2
const ROW_GAP = 12;
const MIN_PICTURE = 72; // below this a picture is too small to recognise; the screen scrolls instead

// The picture size that lets both rows of cards fit between the grid's top and the footer.
export function pictureSize(screenHeight, gridTop, gridWidth) {
  const widest = Math.max(MIN_PICTURE, gridWidth * 0.48 - 16); // a full card (48% wide, minus padding and border)
  if (gridTop == null || !gridWidth) return Math.min(widest, 160);
  const fits = (screenHeight - gridTop - FOOTER_SPACE - ROW_GAP) / 2 - CARD_EXTRA;
  return Math.max(MIN_PICTURE, Math.min(widest, Math.floor(fits)));
}

// Handles both "multiple_choice" (see a word, pick the meaning)
// and "listen_select" (hear a word, pick the meaning).
// Key-word questions can carry pictures (made by `python -m app.build_vocab --images`):
//   prompt.images  { option: url }  every option is a picture card ("Which one means 'light'?")
//   prompt.image   url              one picture shown above the word being asked about
export default function ChoiceExercise({ exercise, lang, locked, onChange }) {
  const { prompt, answer, type } = exercise;
  const isListen = type === 'listen_select';
  const word = isListen ? prompt.audio_word : prompt.text;
  const pictures = prompt.images;

  const options = useMemo(
    () => shuffle([answer.value, ...(answer.distractors || [])]),
    [exercise.id]
  );
  const [selected, setSelected] = useState(null);

  // Where the picture grid sits on screen, so the pictures can shrink to fit above the footer.
  const { height: screenHeight } = useWindowDimensions();
  const grid = useRef(null);
  const [gridBox, setGridBox] = useState({ top: null, width: 0 });
  const measureGrid = () =>
    grid.current?.measureInWindow((x, y, width) => {
      setGridBox((old) => (old.top === y && old.width === width ? old : { top: y, width }));
    });
  // Measure again once the screen has settled: a teaching card above the question (fonts,
  // word chips) can finish laying out after the grid, pushing it down without the grid noticing.
  useEffect(() => {
    if (!pictures) return undefined;
    const timers = [100, 400, 1000].map((ms) => setTimeout(measureGrid, ms));
    return () => timers.forEach(clearTimeout);
  }, [pictures, screenHeight]);
  const size = pictureSize(screenHeight, gridBox.top, gridBox.width);

  useEffect(() => {
    if (isListen) speak(word, lang);
  }, []);

  const choose = (option) => {
    if (locked) return;
    setSelected(option);
    onChange(option);
  };

  if (pictures) {
    // Picture cards, two per row, sized so both rows fit on one screen with the Check button.
    // Tapping one picks it and says the word aloud.
    const pictureStyle = [styles.cardImage, { width: size, height: size }];
    return (
      <View>
        <Text style={styles.pictureQuestion}>{prompt.instruction}</Text>
        <View ref={grid} onLayout={measureGrid} style={styles.grid}>
          {options.map((option) => {
            const isSelected = selected === option;
            return (
              <Pressable
                key={option}
                onPress={() => {
                  if (!locked) speak(option, lang);
                  choose(option);
                }}
                accessibilityRole="button"
                accessibilityLabel={option}
                accessibilityState={{ selected: isSelected }}
                style={({ pressed }) => [
                  styles.card,
                  isSelected && styles.optionSelected,
                  pressed && !locked && { transform: [{ scale: 0.97 }] },
                ]}
              >
                {pictures[option] ? (
                  <Image source={{ uri: pictures[option] }} style={pictureStyle} resizeMode="cover" />
                ) : (
                  <View style={pictureStyle} />
                )}
                <Text style={[styles.cardText, isSelected && styles.optionTextSelected]}>{option}</Text>
              </Pressable>
            );
          })}
        </View>
      </View>
    );
  }

  return (
    <View>
      <Text style={styles.instruction}>{prompt.instruction}</Text>
      {prompt.image ? (
        <Image source={{ uri: prompt.image }} style={styles.picture} resizeMode="cover" accessibilityIgnoresInvertColors />
      ) : null}
      {isListen ? null : <Text style={[styles.word, word.length > 24 && styles.sentence]}>{word}</Text>}
      {/* Concept questions are in English, so they have no Listen button. */}
      {prompt.audio === false ? null : <SpeakerButton text={word} lang={lang} />}

      <View style={styles.options}>
        {options.map((option) => {
          const isSelected = selected === option;
          return (
            <Pressable
              key={option}
              onPress={() => choose(option)}
              accessibilityRole="button"
              accessibilityState={{ selected: isSelected }}
              style={[styles.option, isSelected && styles.optionSelected]}
            >
              <Text style={[styles.optionText, isSelected && styles.optionTextSelected]}>
                {option}
              </Text>
            </Pressable>
          );
        })}
      </View>
    </View>
  );
}

const styles = StyleSheet.create({
  instruction: { fontSize: 16, color: colors.muted, marginBottom: 18 },
  word: {
    fontFamily: fonts.scripture,
    fontSize: 40,
    color: colors.ink,
    textAlign: 'center',
    marginBottom: 14,
  },
  sentence: { fontSize: 22, lineHeight: 32, textAlign: 'left' }, // whole verses and questions
  options: { marginTop: 28, gap: 10 },
  option: {
    paddingVertical: 16,
    paddingHorizontal: 18,
    borderRadius: radius.option,
    borderWidth: 2,
    borderColor: colors.line,
    backgroundColor: colors.card,
  },
  optionSelected: { borderColor: colors.lapis, backgroundColor: colors.lapisTint },
  optionText: { fontSize: 18, color: colors.ink },
  optionTextSelected: { color: colors.lapisDark, fontWeight: '600' },
  picture: {
    width: 160,
    height: 160,
    alignSelf: 'center',
    borderRadius: radius.option,
    backgroundColor: colors.line,
    marginBottom: 14,
  },
  pictureQuestion: { fontSize: 22, lineHeight: 30, fontWeight: '700', color: colors.ink, marginBottom: 14 },
  grid: { flexDirection: 'row', flexWrap: 'wrap', justifyContent: 'space-between', rowGap: ROW_GAP },
  card: {
    width: '48%',
    padding: 6,
    borderRadius: radius.option,
    borderWidth: 2,
    borderColor: colors.line,
    backgroundColor: colors.card,
    alignItems: 'center',
    gap: 4,
  },
  cardImage: { borderRadius: radius.option - 4, backgroundColor: colors.line }, // size set in the component
  cardText: { fontSize: 16, lineHeight: 20, color: colors.ink, textAlign: 'center', paddingBottom: 2 },
});
