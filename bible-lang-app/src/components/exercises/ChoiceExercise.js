import { useEffect, useMemo, useState } from 'react';
import { Image, Pressable, Text, View, StyleSheet } from 'react-native';
import SpeakerButton, { speak } from '../SpeakerButton';
import { colors, fonts, radius } from '../../theme';
import { shuffle } from '../../utils/text';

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

  useEffect(() => {
    if (isListen) speak(word, lang);
  }, []);

  const choose = (option) => {
    if (locked) return;
    setSelected(option);
    onChange(option);
  };

  if (pictures) {
    // Picture cards, two per row. Tapping one picks it and says the word aloud.
    return (
      <View>
        <Text style={styles.pictureQuestion}>{prompt.instruction}</Text>
        <View style={styles.grid}>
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
                  <Image source={{ uri: pictures[option] }} style={styles.cardImage} resizeMode="cover" />
                ) : (
                  <View style={styles.cardImage} />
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
  pictureQuestion: { fontSize: 22, lineHeight: 30, fontWeight: '700', color: colors.ink, marginBottom: 20 },
  grid: { flexDirection: 'row', flexWrap: 'wrap', justifyContent: 'space-between', rowGap: 12 },
  card: {
    width: '48%',
    padding: 8,
    borderRadius: radius.option,
    borderWidth: 2,
    borderColor: colors.line,
    backgroundColor: colors.card,
    alignItems: 'center',
    gap: 8,
  },
  cardImage: { width: '100%', aspectRatio: 1, borderRadius: radius.option - 4, backgroundColor: colors.line },
  cardText: { fontSize: 17, color: colors.ink, textAlign: 'center', paddingBottom: 4 },
});
